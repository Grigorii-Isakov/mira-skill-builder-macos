# Проверка, отладка и выпуск

## Установка и обновление комплекта

Публичный репозиторий: [aiagent-cinimex/mira-skill-builder](https://github.com/aiagent-cinimex/mira-skill-builder).

Для первоначальной установки скачай один из архивов:

- стабильное имя последнего выпуска: [mira-skill-builder.zip](https://github.com/aiagent-cinimex/mira-skill-builder/releases/latest/download/mira-skill-builder.zip);
- закреплённая версия: [mira-skill-builder-0.2.3.zip](https://github.com/aiagent-cinimex/mira-skill-builder/releases/download/v0.2.3/mira-skill-builder-0.2.3.zip).

Распакуй единственный корневой каталог `mira-skill-builder/` в `$CODEX_HOME/skills` либо, если `CODEX_HOME` не задан, в `~/.codex/skills`. Стабильный архив является дубликатом версионного файла соответствующего выпуска.

Перед каждой новой задачей сначала запусти `scripts/resolve.py`. При разрешённом сетевом доступе он использует [index.json](https://github.com/aiagent-cinimex/mira-skill-builder/releases/latest/download/index.json) и отдельную подпись [index.json.sig](https://github.com/aiagent-cinimex/mira-skill-builder/releases/latest/download/index.json.sig). Без разрешения на сеть передай `--offline`. При успехе перейди в каталог из поля `root` и читай `SKILL.md`, `references/` и запускай `scripts/` только из выбранной версии. В пределах этой задачи повторно `resolve.py` не запускай.

## Зависимости

- Windows и установленная платформа 1С с `1cv8.exe` и Конфигуратором;
- Python 3.10 или новее;
- пакет `jsonschema>=4.23,<5`;
- пакет `cryptography>=41` для проверки подписи обновлений;
- PowerShell 7 (`pwsh`) для COM-проверки;
- тестовая база, доступная по локально заданной `MIRA_1C_CONNECTION`.

Установка Python-зависимости:

```powershell
python -m pip install "jsonschema>=4.23,<5" "cryptography>=41"
```

## Полный пример PowerShell

Запускай из корня распакованного `mira-skill-builder`. Пример копирует учебный навык; для реальной задачи замени его содержимое и `skill_name` в рабочей копии.

```powershell
$ErrorActionPreference = "Stop"

function Invoke-Mira([string[]] $Arguments) {
    $json = & python -B scripts/mira.py @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "mira.py завершился с кодом $LASTEXITCODE"
    }
    return ($json | ConvertFrom-Json)
}

$networkAllowed = $false # Поставь $true только при разрешённом сетевом доступе.
$resolveArguments = @("scripts/resolve.py", "--target", "1.0.4.90")
if (-not $networkAllowed) { $resolveArguments += "--offline" }
$resolvedJson = & python -B @resolveArguments
if ($LASTEXITCODE -ne 0) { throw "Не удалось выбрать совместимую редакцию комплекта" }
$resolved = $resolvedJson | ConvertFrom-Json
if (-not $resolved.root) { throw "resolve.py не вернул каталог выбранной версии" }
$selectedRoot = [IO.Path]::GetFullPath([string]$resolved.root)
if (-not (Test-Path -LiteralPath (Join-Path $selectedRoot "SKILL.md") -PathType Leaf)) {
    throw "В выбранном каталоге отсутствует SKILL.md: $selectedRoot"
}
Set-Location -LiteralPath $selectedRoot
# Продолжай по SKILL.md и references выбранной версии; resolve.py повторно не запускай.

$platforms = Invoke-Mira @("platforms")
if (-not $platforms.platforms) { throw "Не найдена платформа 1С" }
$platforms.platforms | Format-Table version, path
$platform = Read-Host "Скопируйте path выбранной совместимой платформы"
if (-not (Test-Path -LiteralPath $platform -PathType Leaf)) {
    throw "Укажите существующий 1cv8.exe из выведенного списка"
}

$workRoot = Join-Path $HOME "mira-skill-work"
$work = Join-Path $workRoot "local_epf_smoke-copy"
$outputRoot = Join-Path $HOME "mira-skill-output"
if (Test-Path -LiteralPath $work) { throw "Рабочий каталог уже существует: $work" }
New-Item -ItemType Directory -Path $workRoot -Force | Out-Null
Copy-Item -LiteralPath "assets\example" -Destination $work -Recurse

Invoke-Mira @("validate", "--source", $work) | Out-Null
$build = Invoke-Mira @("build", "--source", $work, "--platform", $platform, "--output", $outputRoot)
$artifact = $build.artifact
if (-not $artifact) { throw "build не вернул путь artifact" }

Invoke-Mira @("verify", "--artifact", $artifact, "--tests", (Join-Path $work "tests.json"), "--platform", $platform) | Out-Null
$manifest = Get-Content -Raw -LiteralPath (Join-Path $artifact "manifest.json") | ConvertFrom-Json
$assets = @()
if ($manifest.PSObject.Properties.Name -contains "assets" -and $null -ne $manifest.assets) {
    $assets = @($manifest.assets)
}
if ($assets.Count -gt 0) {
    throw "Артефакт содержит Python-материалы: выполните обязательную пробу из раздела 'Проверка Python-материалов' до package"
}
$package = Invoke-Mira @("package", "--artifact", $artifact)
$package
```

`--output` у `build` — родительский каталог. Точный вложенный каталог `<skill_name>/<version>` бери только из поля `artifact` результата `build` и передавай в `verify` и `package`. Этот короткий проход автоматически доходит до `package` только для навыка без Python-материалов; при наличии `assets` продолжи по обязательному разделу ниже.

## Тестовый файл

`tests.json` использует формат фабрики:

```json
{
  "skill_name": "local_example",
  "cases": [
    {
      "id": "basic",
      "description": "Проверяет основной результат.",
      "arguments": {},
      "expect": {
        "mode": "exact",
        "value": {}
      },
      "timeout_seconds": 300
    }
  ]
}
```

Поддерживаемые ожидания:

| `mode` | Назначение |
| --- | --- |
| `exact` | Полное равенство результата `value` |
| `subset` | Ожидаемый объект или начало массива являются подмножеством результата |
| `schema` | Результат соответствует JSON Schema из `schema` |
| `number_tolerance` | Число равно `value` с допуском `tolerance` |
| `error` | Ожидается диагностическая ошибка с указанным кодом |

`expect` сравнивается со значением результата EPF. Если 1С вернула структуру с полем `value`, проверяющий PowerShell отдаёт Python уже содержимое этого поля. Не добавляй оболочку `{"value": ...}` в ожидание без фактической вложенности бизнес-результата.

## Обязательная матрица

Для каждого параметра проверь:

- основной непустой случай;
- пропуск обязательного поля;
- `null`, неверный тип и граничное значение;
- пустой успешный результат;
- каждое значение enum;
- совместное применение фильтров;
- существующее частичное значение и отсутствующее значение для текстового фильтра;
- другую организацию и ограниченного пользователя, если навык читает бизнес-данные.

Для аналитики независимо сверяй количество строк, суммы и ключевые разрезы. Тест не должен вычислять ожидаемый итог тем же алгоритмом, что EPF.

### Независимый эталон отчёта

Для заданного отчёта не проси пользователя вручную назвать ожидаемые суммы, если их можно получить из разрешённой тестовой базы. До запуска проверяемой EPF:

1. Найди штатный вариант отчёта и необходимые настройки по фактическим данным базы. Выбери два разных периода, в каждом из которых штатный отчёт возвращает непустой результат.
2. Сформируй отчёт штатным механизмом с теми же правами, организацией, периодом и существенными отборами, но без вызова проверяемой EPF.
3. Считай исходную строку `Итого` и сверь её независимым способом: например, с суммой видимых детальных строк либо с другим штатным источником тех же показателей. Зафиксируй правила округления, валюту и исключённые строки.
4. Перенеси в `tests.json` только необходимые ожидаемые поля для обоих непустых периодов. Добавь отдельный случай с неверным периодом, например с началом позже окончания, и ожидай диагностическую ошибку.
5. Удали промежуточные табличные документы и сырые выгрузки. Не оставляй в исходниках персональные данные, представления контрагентов и значения, не нужные проверке контракта.

Если внешний COM-вызов упирается в изменяемый параметр платформенного объекта, не передавай такой объект через границу COM/сервера. Для доступного экспортного серверного метода можно штатно вызвать `ДлительныеОперации.ВыполнитьФункцию`: передай только сериализуемые значения, создай изменяемые настройки внутри серверного вызова и верни отделённую структуру или табличный результат. Этот приём не разрешает вызывать неэкспортные методы, обходить права или изменять данные.

Такой эталон подтверждает выбранный вариант отчёта, два периода, конкретные отборы, пользователя и релиз базы. Он не доказывает другие периоды, права, скрытые настройки, конфигурации и релизы. Сверка строки `Итого` с деталями того же отчёта проверяет внутреннюю согласованность, но не независимость источника; где возможно, добавь второй штатный источник. Результат самой проверяемой EPF никогда не используй как эталон.

Если получить или независимо сверить эталон не удалось, не угадывай значения и не заменяй их ответом проверяемой EPF. Останови выпуск, укажи недоступный источник или право и не создавай проверенный пакет.

## Проверка Python-материалов

Обычная проверка `mira.py verify` с полным `tests.json` остаётся обязательной. Она сама исключает случаи `ARGUMENT_SCHEMA_MISMATCH` из COM-запуска. Для отдельной проверки материала сначала дождись успешного `verify`, затем выбери из полного файла только уже прошедшие случаи с допустимыми аргументами, которые гарантированно не изменяют данные. Не передавай прямому `verify-com.ps1` полный `tests.json`: этот скрипт сам не отфильтровывает ошибочные случаи.

Получай полный результат выбранных read-only случаев напрямую в JSON-файл, не копируя сокращённый вывод терминала вручную:

```powershell
$resultFile = Join-Path $work "full-epf-result.json"
$fullTestsPath = Join-Path $work "tests.json"
$fullTests = Get-Content -Raw -LiteralPath $fullTestsPath | ConvertFrom-Json
$readOnlyCaseIds = @(
    # Перечисли id только успешных read-only cases из полного tests.json.
)
if ($readOnlyCaseIds.Count -eq 0) { throw "Не выбраны read-only cases" }

$captureCases = @($fullTests.cases | Where-Object { $readOnlyCaseIds -contains $_.id })
if ($captureCases.Count -ne $readOnlyCaseIds.Count) { throw "Не все выбранные cases найдены" }
if (@($captureCases | Where-Object { $_.expect.mode -eq "error" }).Count -ne 0) {
    throw "Для получения материала нельзя использовать ошибочные cases"
}

$captureTests = Join-Path $work (".capture-readonly-" + [guid]::NewGuid().ToString("N") + ".json")
try {
    [ordered]@{skill_name = $fullTests.skill_name; cases = $captureCases} |
        ConvertTo-Json -Depth 100 |
        Set-Content -LiteralPath $captureTests -Encoding utf8NoBOM
    & pwsh -NoProfile -File scripts/verify-com.ps1 `
        -Artifact $artifact -Tests $captureTests -Platform $platform |
        Set-Content -LiteralPath $resultFile -Encoding utf8NoBOM
    if ($LASTEXITCODE -ne 0) { throw "Не удалось получить полный результат EPF" }
}
finally {
    Remove-Item -LiteralPath $captureTests -Force -ErrorAction SilentlyContinue
}
```

Временный capture-файл содержит исходный `skill_name` и только выбранный массив `cases`; полный `tests.json` не изменяется и используется обычным `verify`. Если EPF реализована по шаблону `Структура("value", PAYLOAD)`, `verify-com.ps1` записывает объект `{"results":[PAYLOAD,...]}`: он уже снял эту внешнюю BSL-структуру и поэтому не воспроизводит вход реального чата. Не передавай `results[i]` материалу напрямую и не собирай нативную оболочку вручную. Для другого вида ответа, включая самостоятельную оболочку `table`, сначала установи фактический live-контракт; `native-input` не доказывает эквивалентность такого ответа.

Для каждого нужного индекса создай отдельный тестовый workspace JSON штатной командой:

```powershell
$captureIndex = 0
$caseRoot = Join-Path $work ("asset-check-" + $captureIndex + "-" + [guid]::NewGuid().ToString("N"))
$nativeInput = Join-Path $caseRoot "native-input.json"
$materialOutput = Join-Path $caseRoot "outputs"
New-Item -ItemType Directory -Path $materialOutput | Out-Null
if ([IO.Path]::GetFullPath($resultFile) -eq [IO.Path]::GetFullPath($nativeInput)) {
    throw "--capture и --output должны быть разными файлами"
}
if (Get-ChildItem -LiteralPath $materialOutput -Force) {
    throw "Каталог выходов материала должен быть пустым"
}
python -B scripts/mira.py native-input `
    --capture $resultFile --index $captureIndex --output $nativeInput
if ($LASTEXITCODE -ne 0) { throw "Не удалось создать нативный вход материала" }
```

`--index` относится к порядку случаев во временном capture-файле, а не к полному `tests.json`. Для каждого индекса создавай новый `$caseRoot`, новый входной файл и отдельный пустой каталог выходов; не переиспользуй их между прогонами. `native-input` не запускает Python: для указанного шаблона EPF он только создаёт полный тестовый JSON нативного workspace-контракта. Не повторяй COM-capture для изменяющего данные навыка: второй вызов может повторить действие.

### Обязательная проба до package

Для каждого непустого read-only случая запусти на созданном `$nativeInput` точную команду материала из `assets[].description` и заголовка `.py`, с теми же `cwd`, аргументами и именами выходов, которые заявлены для `sandbox_exec`, и направь все выходы только в пустой `$materialOutput`. Не извлекай `PAYLOAD` вручную перед запуском.

Проверь код завершения, stderr, JSON-статус и наличие каждого обязательного файла. Содержимое каждого выхода независимо сверь с COM-эталоном этого случая; сравни значения, применённые периоды и отборы, формат, размер и SHA-256. Повтори для всех заявленных форматов. Если команда завершилась ошибкой, статус или schema неверны, либо отсутствует хотя бы один обязательный выход, не вызывай `package`.

Отдельно подай повреждённый JSON, отсутствующий или неверный `value.value`, ошибочный статус, `success: false`, непустые `error`/`errors` и некорректные служебные поля. Материал должен отказать без обязательных выходов. Не отправляй содержимое тестовой базы хосту или внешнему сервису; входы и сверка остаются в разрешённом локальном workspace и песочнице.

### Live-цепочка после установки

1. Вызови установленный EPF с нужными параметрами. Для большого ответа используй путь полного JSON из `workspace_result.workspace_file.path`, а не сокращённое представление в контексте. Если результат мал и отдельного пути нет, сохрани точный JSON-объект в workspace без изменения структуры.
2. Для каждого требуемого материала вызови `skill_asset_stage` с точными `skill_name` и `asset_name` из описания. `infobase_id` передавай только из доверенного контекста другой подключённой базы, не угадывай и не спрашивай его у пользователя. Проверь `ok`, `path`, `size_bytes`, `sha256` и `description`; хеш и размер должны совпасть с итоговым manifest.
3. Передай полный `path` каждого материала и путь JSON-результата без изменений в `sandbox_exec.input_paths`. Используй заявленную команду. При `cwd=chat` убери префикс `chat/` только в путях команды; в `input_paths` оставь полные workspace-пути. Включи все необходимые скрипты и шаблоны.
4. Проверь `ok`, `exit_code`, `timed_out`, stderr и `persisted_files`. Материал обязан сохранить все заявленные выходы в `chat/` или `run/`; stdout используй только для компактного JSON-статуса, а не для передачи бинарных файлов.
5. Для каждого выхода отдельно проверь формат, размер и SHA-256. Значения внутри каждого файла независимо сверь со штатными отчётами при тех же периодах, отборах и правах. Разные наборы параметров не объединяй в одну таблицу или итог без заявленного правила сопоставимости.
6. Каждый проверенный выход опубликуй отдельным `workspace_publish_file`, передав его `path`, безопасное `file_name` и `media_type`. Сверь SHA-256 и размер в `published_file` с проверенным workspace-файлом.

Если обязательного отчёта или части данных нет, проверь заявленное поведение `partial` или диагностический отказ. Не публикуй файл, который молча заменяет пропуски нулями, смешивает несовместимые отборы либо содержит сырые выгрузки или секреты.

Для HTML проверь экранирование входного текста, отсутствие скриптов и внешних ресурсов. Для Excel проверь типы чисел и дат, отсутствие макросов, внешних связей и формул, возникших из недоверенного текста. После сверки удали полный JSON, сырые входы и промежуточные выходы, которые не являются выпускным артефактом или опубликованным результатом. Локальный запуск Python подтверждает только локальный процесс; live-песочница доказана лишь цепочкой `skill_asset_stage` → `sandbox_exec` → `workspace_publish_file` в текущем пользовательском контексте.

## Проверка через COM

Команда:

```powershell
python -B scripts/mira.py verify --artifact DIR --tests FILE --platform ПУТЬ_К_1cv8.exe
```

Она вызывает:

```powershell
pwsh -NoProfile -File scripts/verify-com.ps1 -Artifact DIR -Tests FILE -Platform ПУТЬ_К_1cv8.exe
```

Строка COM находится только в переменной окружения `MIRA_1C_CONNECTION`. Не передавай её через argv, файлы, stdout или диагностический отчёт.

Успешный stdout PowerShell — ровно один JSON-объект:

```json
{"results":["результат первого случая","результат второго случая"]}
```

В `results` находятся значения EPF без оболочки `value`, в порядке `cases`. Любая диагностика идёт в stderr; ошибка завершает процесс ненулевым кодом.

Живой COM-вызов пути проверки до установки подтверждён для Миры `1.0.4.90` в тестовой БП с доступным `AI_EPFFactoryDevelopment`. Не предполагай наличие команды в каждой базе и версии. При несовпадении целевой и тестовой версии проверь обе через `resolve.py` и явно назови границу доказательства.

## Что подтверждают этапы

| Этап | Подтверждает | Не подтверждает |
| --- | --- | --- |
| `validate` | Поля manifest, схема, экспортная сигнатура и базовые зависимости | Компиляцию и бизнес-результат |
| `build` | Создание конкретного непустого EPF, manifest и хешированных материалов | Выполнение EPF и Python |
| `verify` | Вызов именно проверяемого SHA-256 EPF, ожидания тестов и неизменность материалов | Исполнение `assets/*.py`, другой релиз, пользователя или непроверенные ветки |
| `package` | Неизменность проверенного артефакта и состав ZIP | Установку, публикацию и live-песочницу |
| Live-цепочка материалов | Получение установленного материала, `sandbox_exec` и публикацию проверенных выходов | Другую базу, пользователя, набор параметров или локальный прогон |

## Диагностика

1. Сохрани код ошибки, stderr и этап; не включай секреты.
2. Раздели ошибку платформы, COM-подключения, отсутствующего API, компиляции BSL, схемы аргументов и бизнес-ожидания.
3. После исправления исходника заново выполни `validate`, `build` и все тесты `verify`. Версию повышай, если исправляется уже выпущенное содержимое; правки черновика до первого выпуска отдельного номера не требуют.
4. После трёх неудачных циклов одной ошибки остановись и зафиксируй блокер.

Таймаут не доказывает остановку фонового задания в 1С. Не запускай тот же изменяющий данные тест повторно, пока не проверен исход предыдущего.

## Упаковка и выдача

`package` допустим только при действующем `verification.json`, привязанном к текущему SHA-256 EPF и тестовому контексту. Изменённый бинарник должен отклоняться.

Перед `package` открой итоговый `manifest.json` и сверь его с исходным `skill.json` и фактическим EPF:

- `skill_name`, `version`, `api_version`, `entrypoint`, совместимость и флаги не изменились при сборке;
- `artifact_id` относится к этой версии навыка;
- `sha256` и `size_bytes` совпадают с проверяемым бинарником;
- каждый объявленный материал присутствует по своему `assets/<имя>`, а его `sha256`, `size_bytes` и описание совпадают с итоговым manifest;
- manifest не содержит строк подключения, машинных путей, тестовых данных и иных секретов.

После этой сверки не меняй EPF, manifest или тестовый контекст. Упаковка не заменяет `verify` и не разрешает обойти его отказ.

Обычный ZIP содержит:

```text
manifest.json
<skill_name>.epf
assets/<имя материала>    # только для объявленных материалов
```

`verification.json`, исходный BSL, тесты и секреты в ZIP не входят. `pipeline/processor.py` относится к legacy pipeline и для маршрута `assets/*.py` не нужен. Установка и публикация выполняются владельцем вручную.

Перед завершением проверь отсутствие временных баз, work-каталогов, строк подключения и разовых диагностических файлов. Сохраняй исходники, тесты, артефакт и готовый ZIP.
