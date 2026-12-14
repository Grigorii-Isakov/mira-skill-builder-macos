"""Выбор установленной редакции Mira Skill Builder для macOS без сети и кэша."""

import argparse
import json
from pathlib import Path
import re
import stat
import sys


KIT_ROOT = Path(__file__).resolve().parents[1]
LOCAL_VERSION = "0.2.3-mac.2"
LOCAL_TARGETS = {"1.0.4.90"}
EPF_CONTRACT = "local-skill-epf/1"
NUMBER = r"(?:0|[1-9][0-9]{0,8})"
EXTENSION_VERSION = re.compile(rf"{NUMBER}(?:\.{NUMBER}){{3}}")

REQUIRED_FILES = (
    "SKILL.md",
    "references/authoring-contract.md",
    "references/mira-api.md",
    "references/verification.md",
    "references/macos.md",
    "assets/example/ObjectModule.bsl",
    "assets/example/skill.json",
    "assets/example/tests.json",
    "scripts/resolve.py",
    "scripts/mira.py",
    "scripts/mira_macos.py",
    "scripts/mac_config.py",
    "scripts/mac-runner.bsl",
    "scripts/epf_skill_builder.py",
    "scripts/expectations.py",
    "scripts/validation.py",
    "scripts/template/SkillTemplate.xml",
    "scripts/template/SkillTemplate/Ext/ObjectModule.bsl",
    "scripts/template/SkillTemplate/Forms/MainForm.xml",
    "scripts/template/SkillTemplate/Forms/MainForm/Ext/Form.xml",
    "scripts/template/SkillTemplate/Forms/MainForm/Ext/Form/Module.bsl",
)


def local_file(name):
    """Проверить компоненты пути, не переходя по символическим ссылкам."""
    path = KIT_ROOT
    parts = Path(name).parts
    try:
        for directory in parts[:-1]:
            path /= directory
            if not stat.S_ISDIR(path.lstat().st_mode):
                return False
        info = (path / parts[-1]).lstat()
        return stat.S_ISREG(info.st_mode) and info.st_size > 0
    except OSError:
        return False


def resolve(args):
    result = {"target": args.target, "test_target": args.test_target, "epf_contract": EPF_CONTRACT}
    if args.target not in LOCAL_TARGETS or (
        args.test_target is not None and args.test_target not in LOCAL_TARGETS
    ):
        return 2, {
            **result,
            "status": "unknown_compatibility",
            "message": "Для целевой и тестовой баз поддерживается только МИРА 1.0.4.90.",
        }
    invalid = [name for name in REQUIRED_FILES if not local_file(name)]
    if invalid:
        return 1, {
            **result,
            "status": "invalid_kit",
            "invalid_files": invalid,
            "message": "Обязательные файлы комплекта отсутствуют, недоступны, пусты или заменены ссылками.",
        }
    return 0, {
        **result,
        "status": "local",
        "version": LOCAL_VERSION,
        "root": str(KIT_ROOT),
        "evidence": "БП и ERP, по версии расширения",
        "message": "Выбрана локальная редакция macOS. Выполнение EPF проверяется отдельно в тестовой базе.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--target", required=True, help="версия Миры в целевой базе")
    parser.add_argument("--test-target", help="версия Миры в тестовой базе")
    parser.add_argument("--offline", action="store_true", help="для совместимости, режим всегда локальный")
    args = parser.parse_args()
    for version in (args.target, args.test_target):
        if version is not None and not EXTENSION_VERSION.fullmatch(version):
            parser.error("версия расширения должна состоять из четырёх чисел, например 1.0.4.90")
    status, result = resolve(args)
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
