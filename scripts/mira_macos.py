"""Локальная проверка EPF в выбранных файловых копиях на macOS."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sys
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile

import epf_skill_builder as builder
from epf_skill_builder import BuildError
from mac_config import ensure_idle, load, session_slot

BACKEND = "macos-mira-factory/1"
CONFIGS = {"BP": ["БухгалтерияПредприятия", "БухгалтерияПредприятияКОРП"],
           "ERP": ["УправлениеПредприятием", "ERPУправлениеПредприятием2"]}
SUPPORTED = {"1.0.4.90"}
SCRIPTS = Path(__file__).resolve().parent
POLICY = "(version 1)(allow default)(deny network-outbound)(allow network-outbound (remote unix-socket))"
HASH = re.compile(r"[0-9a-f]{64}")
VERSION = re.compile(r"[0-9]+(?:\.[0-9]+){3}")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def ensure_bases(bases):
    if not bases or len(set(bases)) != len(bases) or set(bases) - CONFIGS.keys():
        raise BuildError("Укажите уникальные тестовые базы BP и/или ERP.")


def regular(path):
    if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size == 0:
        raise BuildError("Ожидался обычный непустой файл без подмены пути.")
    return path


def preflight(platform, bases, config):
    ensure_bases(bases)
    targets = load(config, bases)
    for exe in (platform, platform.with_name("1cv8c"), platform.with_name("ibcmd"),
                Path("/usr/bin/sandbox-exec"), Path("/usr/sbin/lsof")):
        if not exe.is_file() or exe.resolve() != exe or not os.access(exe, os.X_OK):
            raise BuildError(f"Недоступен исполняемый файл {exe.name}. Проверьте состав установки.")
    for target in targets.values():
        ensure_idle(target)
    return targets


def platform_command(exe, arguments, directory, seconds, label):
    env = os.environ.copy()
    env.pop("MIRA_1C_CONNECTION", None)
    env.pop("MIRA_MAC_CONFIG", None)
    if not exe.is_file() or not os.access(exe, os.X_OK) or exe.resolve() != exe:
        raise BuildError(f"Не найден исполняемый файл {exe.name} выбранной платформы.")
    # Не попадают в вывод пути подключения, параметры запросов, авторизация и данные 1С.
    command = ["/usr/bin/sandbox-exec", "-p", POLICY, str(exe), *arguments]
    proc = subprocess.Popen(command, cwd=directory, env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        code = proc.wait(timeout=seconds)
    except subprocess.TimeoutExpired:
        raise BuildError(f"{label}: таймаут. Процесс {proc.pid} мог продолжить работу. "
                         "Проверьте состояние сеанса, не повторяйте автоматически.") from None
    if code != 0:
        raise BuildError(f"{label}: код 1С {code}. Проверьте релиз, пользователя и доступность копии.")


def extension_info(platform, base, db, root, user):
    # Запрашиваем именно конфигурацию БД. Экспорт XML выполняется отдельно, в служебной базе.
    ibcmd = platform.with_name("ibcmd")
    cfe = root / (base + ".cfe")
    xml = root / ("xml-" + base)
    platform_command(ibcmd, ["config", "save", "--user=" + user, "--db-path=" + str(db),
                     "--data=" + str(root / ("db-" + base)), "--extension=AI_Агент", "--db", str(cfe)],
                     root, 180, base + ": чтение установленного расширения")
    digest = builder.sha256_file(regular(cfe))
    platform_command(ibcmd, ["config", "export", "--threads=1", "--file=" + str(cfe),
                     "--db-path=" + str(root / "service"), "--data=" + str(root / ("xml-data-" + base)),
                     str(xml)], root, 180, base + ": проверка расширения")
    try:
        config = ET.parse(regular(xml / "Configuration.xml")).getroot().find("{*}Configuration")
        if config is None or config.findtext("{*}Properties/{*}Name") != "AI_Агент":
            raise BuildError(f"{base}: не найдено расширение AI_Агент.")
        version = config.findtext("{*}Properties/{*}Version")
    except ET.ParseError:
        raise BuildError(f"{base}: неверный XML расширения.") from None
    if version not in SUPPORTED:
        raise BuildError(f"{base}: версия Миры не поддерживается этой редакцией.")
    module = regular(xml / "CommonModules/AI_EPFFactoryDevelopment/Ext/Module.bsl")
    return {"mira_version": version, "cfe_sha256": digest, "factory_sha256": builder.sha256_file(module)}


def render_runner(code, root, targets):
    # В обработку попадают только адреса выбранных копий и проверенные имена.
    # Значения подставляются за один проход, без рекурсивных замен маркеров.
    def literal(value):
        if not value or '"' in value or any(not c.isprintable() for c in value):
            raise BuildError("Недопустимый параметр временной обработки.")
        return '"' + value + '"'

    lines = []
    for base, target in targets.items():
        lines.extend([
            "    Путь = " + literal(str(target.database)) + ";",
            '    Если Подключение = "File=""" + Путь + """;" Или Подключение = "File=""" + Путь + "/"";" Тогда',
            "        Ключ = " + literal(base) + ";",
            "        ИмяДляПроверки = " + literal(target.user) + ";",
            "    КонецЕсли;",
        ])
    markers = {"__RUN_ROOT__": literal(str(root) + "/"), "__TARGETS__": "\n".join(lines)}
    if not targets or any(code.count(k) != 1 for k in markers):
        raise BuildError("Неполный шаблон тестового клиента.")
    return re.sub("|".join(markers), lambda match: markers[match.group()], code)


def compile_runner(platform, root, targets):
    tree = root / "runner-source"
    shutil.copytree(builder.DEFAULT_TEMPLATE_DIR, tree)
    xml, obj = builder.specialize_template(*builder.find_template_files(tree), "local_mac_factory_probe")
    form = obj.parents[1] / "Forms/MainForm/Ext/Form.xml"
    header = form.read_text(encoding="utf-8-sig").split("<ChildItems>", 1)[0]
    form.write_text(header + '<Events><Event name="OnOpen">ПриОткрытии</Event></Events>'
                    '<Attributes/></Form>', encoding="utf-8-sig")
    code = (SCRIPTS / "mac-runner.bsl").read_text(encoding="utf-8-sig")
    code = render_runner(code, root, targets)
    (form.parent / "Form/Module.bsl").write_text(code, encoding="utf-8-sig")
    runner = root / "runner.epf"
    builder.build_epf(xml, runner, platform, root / "service")
    return runner


def decode(raw):
    def unique(items):
        data = dict(items)
        if len(data) != len(items):
            raise ValueError("duplicate key")
        return data

    def reject(_):
        raise ValueError("nonfinite")

    try:
        return json.loads(raw, object_pairs_hook=unique, parse_constant=reject)
    except (ValueError, RecursionError, TypeError):
        raise BuildError("Некорректный ответ тестового клиента 1С.") from None


def result_values(reply, request):
    base = request["base"]
    if (not isinstance(reply, dict) or reply.get("base") != base or reply.get("nonce") != request["nonce"]):
        raise BuildError(f"{base}: ответ не принадлежит этому запуску.")
    rows = reply.get("results")
    if reply.get("stage") == "target":
        target = str(reply.get("configuration", ""))
        if re.fullmatch(r"[а-яёА-ЯЁa-zA-Z0-9_]{1,100}", target):
            raise BuildError(f"{base}: неожиданные параметры сеанса {target}, "
                             f"пользователь совпал: {reply.get('account_ok') is True}, "
                             f"платформа совпала: {reply.get('platform') == request['platform']}.")
    if reply.get("ok") is not True or reply.get("stage") != "done":
        stage = reply.get("stage")
        stage = stage if isinstance(stage, str) and re.fullmatch("[a-z]{1,24}", stage) else "unknown"
        n = len(rows) if isinstance(rows, list) else 0
        raise BuildError(f"{base}: проверка не завершена. Этап {stage}, получено ответов {n}. "
                         "Не повторяйте автоматически при неопределённом состоянии задания.")
    if (reply.get("account_ok") is not True or reply.get("configuration") not in request["configurations"]
            or not VERSION.fullmatch(str(reply.get("release", "")))
            or reply.get("platform") != request["platform"] or reply.get("sha256") != request["sha256"]
            or not isinstance(rows, list) or len(rows) != len(request["cases"])):
        raise BuildError(f"{base}: неверный контур, бинарник или число результатов.")
    values = []
    for row, test in zip(rows, request["cases"], strict=True):
        if not isinstance(row, dict) or row.get("case_id") != test["case_id"]:
            raise BuildError(f"{base}: нарушен порядок тестов.")
        value = decode(row.get("result_json"))
        if isinstance(value, dict):
            error = value.get("error")
            if error is not None and not (isinstance(error, str) and not error.strip()):
                if not isinstance(error, dict) or not isinstance(error.get("code"), str) or not error["code"].strip():
                    raise BuildError(f"{base}: неизвестная ошибка EPF.")
                value = {"error": error}
            elif "value" in value:
                value = value["value"]
        values.append(value)
    return values


def allowed_configs(manifest, base):
    rule = manifest["compatibility"]
    names = CONFIGS[base] if rule["universal"] else [
        t["configuration"] for t in rule["targets"] if t["configuration"] in CONFIGS[base]]
    if not names:
        raise BuildError(f"{base}: база не входит в целевые конфигурации манифеста.")
    return names


def check_release(manifest, configuration, release):
    """Границы включительные. tested_through служит только справкой."""
    rule = manifest["compatibility"]
    if rule["universal"]:
        return

    def parts(value):
        numbers = list(builder.release_parts(value))
        while numbers and numbers[-1] == 0:
            numbers.pop()
        return tuple(numbers)

    actual = parts(release)
    for target in rule["targets"]:
        if target["configuration"] != configuration:
            continue
        low, high = target.get("min_release"), target.get("max_release")
        if (not low or parts(low) <= actual) and (not high or actual <= parts(high)):
            return
    raise BuildError("Релиз базы не входит в диапазон совместимости манифеста.")


def run(snapshot, manifest, cases, platform, bases, tests_hash, compare, config):
    ensure_bases(bases)
    if manifest["dangerous"] or manifest["require_confirmation"]:
        raise BuildError("Автопроверка на macOS предназначена для проверенных навыков чтения и расчёта.")
    for base in bases:
        allowed_configs(manifest, base)
    targets = preflight(platform, bases, config)
    reports = []
    with tempfile.TemporaryDirectory(prefix="mira-verify-", dir="/private/tmp") as tmp:
        root = Path(tmp)
        binary = root / "checked.epf"
        shutil.copyfile(snapshot / (manifest["skill_name"] + ".epf"), binary)
        runner = compile_runner(platform, root, targets)
        runner_hash = builder.sha256_file(runner)
        for base in bases:
            target = targets[base]
            with session_slot(target) as db:
                info = extension_info(platform, base, db, root, target.user)
                request = {"base": base, "nonce": secrets.token_hex(24), "platform": platform.parent.name,
                           "configurations": allowed_configs(manifest, base),
                           "schema_json": json.dumps(manifest["parameters"], ensure_ascii=False, allow_nan=False),
                           "cases": [{"case_id": c["id"], "arguments_json": json.dumps(c["arguments"],
                                      ensure_ascii=False, allow_nan=False), "timeout_seconds": c.get("timeout_seconds", 30)}
                                     for c in cases]}
                for key in ("skill_name", "api_version", "sha256", "size_bytes"):
                    request[key] = manifest[key]
                payload = json.dumps(request, ensure_ascii=False).encode()
                task = root / (base + ".json")
                task.write_bytes(payload)
                output = root / (base + ".result.json")
                if (output.exists() or output.is_symlink() or builder.sha256_file(regular(binary)) != manifest["sha256"]
                        or builder.sha256_file(regular(runner)) != runner_hash):
                    raise BuildError("Изменились файлы локальной проверки.")
                ensure_idle(target)
                print(f"{base}: запускается {runner} (SHA-256 {runner_hash}). "
                      "Если 1С запросит разрешение, сверьте текущий путь к обработке.", file=sys.stderr, flush=True)
                platform_command(platform.with_name("1cv8c"), ["ENTERPRISE", "/F", str(db), "/N", target.user,
                    "/WA-", "/DisableStartupDialogs", "/DisableStartupMessages", "/AllowExecuteScheduledJobs",
                    "-Off", "/DisableHomePageForms", "/Execute", str(runner), "/Out", str(root / (base + ".log"))],
                    root, 180 + sum(c["timeout_seconds"] for c in request["cases"]), base + ": проверка EPF")
                if not output.is_file():
                    raise BuildError(f"{base}: клиент завершился без протокола проверки.")
                if (task.read_bytes() != payload or builder.sha256_file(binary) != manifest["sha256"]
                        or builder.sha256_file(runner) != runner_hash):
                    raise BuildError(f"{base}: подмена файлов проверки.")
                reply = decode(regular(output).read_bytes())
                values = result_values(reply, request)
                check_release(manifest, reply["configuration"], reply["release"])
                compare(cases, values)
                evidence = {k: reply[k] for k in ("base", "configuration", "release", "platform", "sha256")}
                evidence.update(info, status="passed", tests_sha256=tests_hash, runtime_tests_passed=len(cases),
                                runner_sha256=runner_hash, results_sha256=sha(json.dumps(values, sort_keys=True,
                                ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()))
                reports.append(evidence)
                print(f"{base}: {evidence['configuration']} {evidence['release']}, "
                      f"МИРА {info['mira_version']}, проверок EPF {len(cases)}.", file=sys.stderr, flush=True)
    return reports


def check_receipt(receipt, manifest, tests, bases, parse_cases):
    ensure_bases(bases)
    data = tests.read_bytes()
    test_hash = sha(data)
    if receipt.get("backend") != BACKEND or receipt.get("tests_sha256") != test_hash:
        raise BuildError("Проверьте заново через фабрику МИРА с текущим файлом тестов.")
    cases, total = parse_cases(data, manifest)
    envs = receipt.get("environments")
    if (not isinstance(envs, list) or len(envs) != len(bases) or any(not isinstance(e, dict) for e in envs)
            or [e.get("base") for e in envs] != bases or receipt.get("tests_total") != total
            or receipt.get("runtime_tests_passed") != len(cases)):
        raise BuildError("Квитанция не покрывает запрошенные базы и тесты.")
    for e in envs:
        if (e.get("configuration") not in allowed_configs(manifest, e["base"])
                or not VERSION.fullmatch(str(e.get("release", ""))) or e.get("status") != "passed"
                or e.get("platform") != receipt.get("platform_version")
                or not VERSION.fullmatch(str(e.get("platform", "")))
                or e.get("mira_version") not in SUPPORTED or e.get("sha256") != manifest["sha256"]
                or e.get("tests_sha256") != test_hash or type(e.get("runtime_tests_passed")) is not int
                or e.get("runtime_tests_passed") != len(cases)
                or any(not HASH.fullmatch(str(e.get(k, ""))) for k in
                       ("cfe_sha256", "factory_sha256", "results_sha256", "runner_sha256"))):
            raise BuildError("Некорректные данные проверки среды 1С.")
        check_release(manifest, e["configuration"], e["release"])


def check_zip(path, digests):
    with zipfile.ZipFile(path) as archive:
        if sorted(archive.namelist()) != sorted(digests) or archive.testzip() is not None:
            raise BuildError("Некорректный состав или контрольная сумма ZIP.")
        for name, digest in digests.items():
            if sha(archive.read(name)) != digest:
                raise BuildError("Содержимое ZIP отличается от проверенного артефакта.")
