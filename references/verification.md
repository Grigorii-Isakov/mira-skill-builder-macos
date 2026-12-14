# Проверка, отладка и выпуск

## Установка и обновление комплекта

Публичный репозиторий: [aiagent-cinimex/mira-skill-builder](https://github.com/aiagent-cinimex/mira-skill-builder).

Для первоначальной установки скачай один из архивов:

- стабильное имя последнего выпуска: [mira-skill-builder.zip](https://github.com/aiagent-cinimex/mira-skill-builder/releases/latest/download/mira-skill-builder.zip);
- закреплённая версия: [mira-skill-builder-0.2.0.zip](https://github.com/aiagent-cinimex/mira-skill-builder/releases/download/v0.2.0/mira-skill-builder-0.2.0.zip).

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
$package = Invoke-Mira @("package", "--artifact", $artifact)
$package
```

`--output` у `build` — родительский каталог. Точный вложенный каталог `<skill_name>/<version>` бери только из поля `artifact` результата `build` и передавай в `verify` и `package`.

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
| `build` | Создание конкретного непустого EPF и manifest | Выполнение модуля в целевой базе |
| `verify` | Вызов именно проверяемого SHA-256 и ожидания тестов | Другой релиз, пользователя или непроверенные ветки |
| `package` | Неизменность проверенного артефакта и состав ZIP | Установку, публикацию и выбор моделью |

## Диагностика

1. Сохрани код ошибки, stderr и этап; не включай секреты.
2. Раздели ошибку платформы, COM-подключения, отсутствующего API, компиляции BSL, схемы аргументов и бизнес-ожидания.
3. После исправления исходника заново выполни `validate`, `build` и все тесты `verify`. Версию повышай, если исправляется уже выпущенное содержимое; правки черновика до первого выпуска отдельного номера не требуют.
4. После трёх неудачных циклов одной ошибки остановись и зафиксируй блокер.

Таймаут не доказывает остановку фонового задания в 1С. Не запускай тот же изменяющий данные тест повторно, пока не проверен исход предыдущего.

## Упаковка и выдача

`package` допустим только при действующем `verification.json`, привязанном к текущему SHA-256 EPF и тестовому контексту. Изменённый бинарник должен отклоняться.

Обычный ZIP содержит в корне ровно:

```text
manifest.json
<skill_name>.epf
```

`verification.json`, исходный BSL, тесты и секреты в ZIP не входят. Установка и публикация выполняются владельцем вручную.

Перед завершением проверь отсутствие временных баз, work-каталогов, строк подключения и разовых диагностических файлов. Сохраняй исходники, тесты, артефакт и готовый ZIP.
