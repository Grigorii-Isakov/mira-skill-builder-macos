#Requires -Version 7.0
[CmdletBinding(DefaultParameterSetName = 'Verify')]
param(
    [Parameter(Mandatory, ParameterSetName = 'Verify')][string]$Artifact,
    [Parameter(Mandatory, ParameterSetName = 'Verify')][string]$Tests,
    [Parameter(Mandatory, ParameterSetName = 'Metadata')][string]$MetadataPath,
    [Parameter(Mandatory)][string]$Platform
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)

function Invoke-OneC {
    param($Object, [string]$Name, [object[]]$Arguments)
    return ,($Object.GetType().InvokeMember(
        $Name, [Reflection.BindingFlags]::InvokeMethod, $null, $Object, $Arguments))
}

function Read-OneCField {
    param($Object, [string]$Name)
    return ,($Object.GetType().InvokeMember(
        $Name, [Reflection.BindingFlags]::GetProperty, $null, $Object, $null))
}

function Read-OneCMetadataNames {
    param($Owner, [string]$Property)
    $members = Read-OneCField $Owner $Property
    $count = [int](Invoke-OneC $members 'Количество')
    $names = [Collections.Generic.List[string]]::new($count)
    if ($Property -ceq 'СтандартныеРеквизиты') {
        # У описаний стандартных реквизитов есть перебор, но нет метода «Получить».
        if ($count -gt 0) {
            foreach ($member in $members) {
                $names.Add([string](Read-OneCField $member 'Имя'))
            }
        }
    }
    else {
        for ($i = 0; $i -lt $count; $i++) {
            $member = Invoke-OneC $members 'Получить' @($i)
            $names.Add([string](Read-OneCField $member 'Имя'))
        }
    }
    if ($names.Count -ne $count) { throw 'metadata enumeration incomplete' }
    return ,($names.ToArray())
}

function Read-OneCMetadataObject {
    param($Metadata, $Object, [string]$CollectionName, [bool]$FactoryAvailable)
    $name = [string](Read-OneCField $Object 'Имя')
    $sections = [Collections.Generic.List[object]]::new()
    $dimensions = @()
    $resources = @()
    if ($CollectionName -in @('Документы', 'Справочники')) {
        $tableParts = Read-OneCField $Object 'ТабличныеЧасти'
        $count = [int](Invoke-OneC $tableParts 'Количество')
        for ($i = 0; $i -lt $count; $i++) {
            $part = Invoke-OneC $tableParts 'Получить' @($i)
            $sections.Add([ordered]@{
                name = [string](Read-OneCField $part 'Имя')
                attributes = Read-OneCMetadataNames $part 'Реквизиты'
                standard_attributes = Read-OneCMetadataNames $part 'СтандартныеРеквизиты'
            })
        }
    }
    else {
        $dimensions = Read-OneCMetadataNames $Object 'Измерения'
        $resources = Read-OneCMetadataNames $Object 'Ресурсы'
    }
    return [ordered]@{
        configuration = [ordered]@{
            name = [string](Read-OneCField $Metadata 'Имя')
            version = [string](Read-OneCField $Metadata 'Версия')
        }
        factory_module_available = $FactoryAvailable
        object = [ordered]@{
            path = $CollectionName + '.' + $name
            name = $name
            attributes = Read-OneCMetadataNames $Object 'Реквизиты'
            standard_attributes = Read-OneCMetadataNames $Object 'СтандартныеРеквизиты'
            tabular_sections = $sections.ToArray()
            dimensions = $dimensions
            resources = $resources
        }
    }
}

function Read-OneCJson {
    param($Connection, [string]$Json)
    $reader = Invoke-OneC $Connection 'NewObject' @('ЧтениеJSON')
    try {
        $null = Invoke-OneC $reader 'УстановитьСтроку' @($Json)
        return ,(Invoke-OneC $Connection 'ПрочитатьJSON' @($reader, $true))
    }
    finally {
        $null = Invoke-OneC $reader 'Закрыть'
    }
}

function New-OneCArguments {
    param($Connection, [Text.Json.JsonElement]$Arguments)
    # EPF может проверять свойства верхнего объекта; вложенные ключи могут быть произвольными.
    $structure = Invoke-OneC $Connection 'NewObject' @('Структура')
    foreach ($field in $Arguments.EnumerateObject()) {
        $value = Read-OneCJson $Connection ($field.Value.GetRawText())
        $null = Invoke-OneC $structure 'Вставить' @($field.Name, $value)
    }
    return ,$structure
}

function Write-OneCJson {
    param($Connection, $Value)
    $writer = Invoke-OneC $Connection 'NewObject' @('ЗаписьJSON')
    $null = Invoke-OneC $writer 'УстановитьСтроку'
    $null = Invoke-OneC $Connection 'ЗаписатьJSON' @($writer, $Value)
    return [string](Invoke-OneC $writer 'Закрыть')
}

$diagnostic = 'Проверка через COM требует Windows и PowerShell 7 той же разрядности, что и платформа 1С.'
try {
    if (-not $IsWindows) { throw 'unsupported platform' }
    $metadataOnly = $PSCmdlet.ParameterSetName -ceq 'Metadata'
    if ($metadataOnly) {
        $diagnostic = 'Нужен путь вида Коллекция.Имя: Документы, Справочники, РегистрыСведений, РегистрыНакопления или РегистрыБухгалтерии.'
        $target = [regex]::Match($MetadataPath,
            '\A(Документы|Справочники|РегистрыСведений|РегистрыНакопления|РегистрыБухгалтерии)\.([\p{L}_][\p{L}\p{Nd}_]*)\z')
        if (-not $target.Success) { throw 'invalid metadata path' }
        $collectionName = $target.Groups[1].Value
        $objectName = $target.Groups[2].Value
    }
    $diagnostic = 'Задайте локально переменную окружения MIRA_1C_CONNECTION.'
    $connectionString = $env:MIRA_1C_CONNECTION
    if ([string]::IsNullOrWhiteSpace($connectionString)) { throw 'missing connection' }

    $diagnostic = 'Укажите существующий файл 1cv8.exe в каталоге выбранной версии 1С.'
    $exe = Get-Item -LiteralPath $Platform
    if ($exe -isnot [IO.FileInfo] -or $exe.Name -ine '1cv8.exe') { throw 'invalid platform' }
    $diagnostic = 'Рядом с выбранным 1cv8.exe не найден comcntr.dll. Установку и регистрацию скрипт не выполняет.'
    $dll = Get-Item -LiteralPath (Join-Path $exe.DirectoryName 'comcntr.dll')
    if ($dll -isnot [IO.FileInfo]) { throw 'missing COM library' }

    if (-not $metadataOnly) {
        $diagnostic = 'Не удалось прочитать manifest.json собранной EPF или его поля некорректны.'
        $manifestPath = Join-Path $Artifact 'manifest.json'
        $manifest = [Text.Json.JsonDocument]::Parse([IO.File]::ReadAllText(
            (Get-Item -LiteralPath $manifestPath).FullName))
        $skillName = $manifest.RootElement.GetProperty('skill_name').GetString()
        $apiVersion = $manifest.RootElement.GetProperty('api_version').GetString()
        $sha256 = $manifest.RootElement.GetProperty('sha256').GetString()
        $epfSize = $manifest.RootElement.GetProperty('size_bytes').GetInt64()
        $schema = $manifest.RootElement.GetProperty('parameters')
        if ($skillName -cnotmatch '\Alocal_[a-zA-Z0-9_.-]+\z' -or $apiVersion -cne 'local-skill-epf/1' -or
            $sha256 -notmatch '\A[0-9a-f]{64}\z' -or $epfSize -le 0 -or
            $schema.ValueKind -ne [Text.Json.JsonValueKind]::Object) { throw 'invalid manifest' }
        $schemaJson = $schema.GetRawText()

        $diagnostic = 'В каталоге артефакта не найден бинарник EPF из манифеста.'
        $epfPath = Join-Path $Artifact ($skillName + '.epf')
        $bytes = [IO.File]::ReadAllBytes((Get-Item -LiteralPath $epfPath).FullName)
        $diagnostic = 'Размер или SHA-256 бинарника EPF не совпадает с manifest.json.'
        $hasher = [Security.Cryptography.SHA256]::Create()
        try {
            $actualHash = [BitConverter]::ToString($hasher.ComputeHash($bytes)).Replace('-', '')
        }
        finally {
            $hasher.Dispose()
        }
        if ($bytes.LongLength -ne $epfSize -or $actualHash -ine $sha256) { throw 'artifact mismatch' }
        $epfBase64 = [Convert]::ToBase64String($bytes)

        $diagnostic = 'Файл тестов должен содержать непустой массив cases для проверяемого навыка.'
        $testDocument = [Text.Json.JsonDocument]::Parse([IO.File]::ReadAllText(
            (Get-Item -LiteralPath $Tests).FullName))
        $testSkill = $testDocument.RootElement.GetProperty('skill_name').GetString()
        $cases = $testDocument.RootElement.GetProperty('cases')
        if ($testSkill -cne $skillName -or $cases.GetArrayLength() -eq 0) { throw 'invalid tests' }
        $timeouts = [Collections.Generic.List[int]]::new()
        for ($i = 0; $i -lt $cases.GetArrayLength(); $i++) {
            $diagnostic = "Некорректный случай cases[$i]: нужны объекты arguments и expect; timeout_seconds от 1 до 300."
            $case = $cases[$i]
            if ($case.GetProperty('arguments').ValueKind -ne [Text.Json.JsonValueKind]::Object -or
                $case.GetProperty('expect').ValueKind -ne [Text.Json.JsonValueKind]::Object) { throw 'invalid case' }
            $timeout = 30
            $timeoutField = [Text.Json.JsonElement]::new()
            if ($case.TryGetProperty('timeout_seconds', [ref]$timeoutField)) {
                if (-not $timeoutField.TryGetInt32([ref]$timeout) -or $timeout -lt 1 -or $timeout -gt 300) {
                    throw 'invalid timeout'
                }
            }
            $timeouts.Add($timeout)
        }
    }

    $diagnostic = 'Не удалось активировать COM выбранной версии 1С. Проверьте разрядность PowerShell и установки платформы.'
    Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;

public static class MiraOneCConnector {
    [ComImport, Guid("00000001-0000-0000-C000-000000000046"),
     InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface ClassFactory {
        void CreateInstance(IntPtr outer, ref Guid iid, [MarshalAs(UnmanagedType.Interface)] out object instance);
        void LockServer([MarshalAs(UnmanagedType.Bool)] bool state);
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true, ExactSpelling = true)]
    static extern IntPtr LoadLibraryExW(string path, IntPtr file, uint flags);

    [UnmanagedFunctionPointer(CallingConvention.StdCall)]
    delegate int GetClassObject(ref Guid clsid, ref Guid iid, [MarshalAs(UnmanagedType.Interface)] out ClassFactory factory);

    public static object Open(string path) {
        // Ищем зависимости рядом с выбранной DLL и в стандартных каталогах Windows.
        IntPtr module = LoadLibraryExW(path, IntPtr.Zero, 0x00000100 | 0x00001000);
        if (module == IntPtr.Zero) throw new Win32Exception(Marshal.GetLastWin32Error());
        var getClassObject = Marshal.GetDelegateForFunctionPointer<GetClassObject>(
            NativeLibrary.GetExport(module, "DllGetClassObject"));
        Guid clsid = new Guid("181E893D-73A4-4722-B61D-D604B3D67D47");
        Guid factoryId = typeof(ClassFactory).GUID;
        Guid dispatchId = new Guid("00020400-0000-0000-C000-000000000046");
        Marshal.ThrowExceptionForHR(getClassObject(ref clsid, ref factoryId, out ClassFactory factory));
        try {
            factory.CreateInstance(IntPtr.Zero, ref dispatchId, out object connector);
            return connector;
        } finally {
            Marshal.ReleaseComObject(factory);
        }
    }
}
'@
    $connector = [MiraOneCConnector]::Open($dll.FullName)
    $diagnostic = 'Не удалось подключиться к тестовой базе 1С. Проверьте локальное подключение и версию платформы.'
    $connection = Invoke-OneC $connector 'Connect' @($connectionString)
    $connectionString = $null
    if ($null -eq $connection) { throw 'missing COM session' }

    $diagnostic = 'В тестовой базе недоступен модуль AI_EPFFactoryDevelopment. EPF не запускалась.'
    $metadata = Read-OneCField $connection 'Метаданные'
    $modules = Read-OneCField $metadata 'ОбщиеМодули'
    $factory = Invoke-OneC $modules 'Найти' @('AI_EPFFactoryDevelopment')
    $factoryExists = $null -ne $factory -and (Read-OneCField $factory 'Имя') -ceq 'AI_EPFFactoryDevelopment'
    if ($metadataOnly) {
        $diagnostic = 'Не удалось прочитать выбранный объект метаданных 1С.'
        $collection = Read-OneCField $metadata $collectionName
        $object = Invoke-OneC $collection 'Найти' @($objectName)
        if ($null -eq $object -or (Read-OneCField $object 'Имя') -ine $objectName) {
            $diagnostic = 'Объект не найден в выбранной коллекции метаданных 1С.'
            throw 'metadata object not found'
        }
        $diagnostic = 'Не удалось прочитать схему выбранного объекта метаданных 1С.'
        $factoryAvailable = $factoryExists -and [bool](Read-OneCField $factory 'Сервер')
        $description = Read-OneCMetadataObject $metadata $object $collectionName $factoryAvailable
        [Console]::Out.WriteLine((ConvertTo-Json -InputObject $description -Depth 8 -Compress))
        return
    }
    if (-not $factoryExists) { throw 'factory module unavailable' }
    $diagnostic = 'В тестовой базе недоступен модуль ДлительныеОперации. EPF не запускалась.'
    $longOperations = Read-OneCField $connection 'ДлительныеОперации'
    if ($null -eq $longOperations) { throw 'long operations unavailable' }

    $results = [Collections.Generic.List[string]]::new()
    for ($i = 0; $i -lt $cases.GetArrayLength(); $i++) {
        $diagnostic = "Не удалось подготовить arguments для cases[$i] средствами 1С."
        $inputs = New-OneCArguments $connection ($cases[$i].GetProperty('arguments'))
        $parameters = Invoke-OneC $connection 'NewObject' @('Структура')
        $null = Invoke-OneC $parameters 'Вставить' @('skill_name', $skillName)
        $null = Invoke-OneC $parameters 'Вставить' @('api_version', $apiVersion)
        $null = Invoke-OneC $parameters 'Вставить' @('parameters_schema_json', $schemaJson)
        $null = Invoke-OneC $parameters 'Вставить' @('epf_base64', $epfBase64)
        $null = Invoke-OneC $parameters 'Вставить' @('sha256', $sha256.ToLowerInvariant())
        $null = Invoke-OneC $parameters 'Вставить' @('arguments', $inputs)
        $operationId = Invoke-OneC $connection 'NewObject' @('УникальныйИдентификатор')
        $options = Invoke-OneC $longOperations 'ПараметрыВыполненияФункции' @($operationId)
        $null = Invoke-OneC $options 'Вставить' @('ЗапуститьВФоне', $true)
        $null = Invoke-OneC $options 'Вставить' @('ОжидатьЗавершение', $timeouts[$i])

        $diagnostic = "Не удалось получить состояние запуска cases[$i] в 1С. Не повторяйте запуск без сверки."
        $operation = Invoke-OneC $longOperations 'ВыполнитьФункцию' @(
            $options, 'AI_EPFFactoryDevelopment.ВыполнитьКоманду', 'factory_verify_epf', $parameters)
        $status = Read-OneCField $operation 'Статус'
        if ($status -ceq 'Ошибка') {
            $diagnostic = "Фоновая проверка cases[$i] завершилась ошибкой в 1С."
            throw 'factory job failure'
        }
        if ($status -cne 'Выполнено') {
            $diagnostic = "Проверка cases[$i] не завершилась в срок. Задание могло продолжиться в 1С; автоматического повтора нет."
            throw 'factory job not complete'
        }
        $diagnostic = "Не удалось прочитать или очистить результат проверки cases[$i] во временном хранилище 1С."
        $address = Read-OneCField $operation 'АдресРезультата'
        if ([string]::IsNullOrWhiteSpace($address)) { throw 'missing result address' }
        try {
            $result = Invoke-OneC $connection 'ПолучитьИзВременногоХранилища' @($address)
        }
        finally {
            $null = Invoke-OneC $connection 'УдалитьИзВременногоХранилища' @($address)
        }

        $diagnostic = "Результат проверки cases[$i] не сериализуется в JSON средствами 1С."
        $json = Write-OneCJson $connection $result
        $document = [Text.Json.JsonDocument]::Parse($json)
        try {
            $value = $document.RootElement
            $factoryError = [Text.Json.JsonElement]::new()
            if ($value.ValueKind -eq [Text.Json.JsonValueKind]::Object -and
                $value.TryGetProperty('error', [ref]$factoryError) -and
                $factoryError.ValueKind -ne [Text.Json.JsonValueKind]::Null -and
                ($factoryError.ValueKind -ne [Text.Json.JsonValueKind]::String -or
                    -not [string]::IsNullOrWhiteSpace($factoryError.GetString()))) {
                $diagnostic = "Проверка cases[$i] вернула ошибку EPF."
                $mode = [Text.Json.JsonElement]::new()
                $code = [Text.Json.JsonElement]::new()
                if ($cases[$i].GetProperty('expect').TryGetProperty('mode', [ref]$mode) -and
                    $mode.ValueKind -eq [Text.Json.JsonValueKind]::String -and $mode.GetString().Trim() -ceq 'error' -and
                    $factoryError.ValueKind -eq [Text.Json.JsonValueKind]::Object -and
                    $factoryError.TryGetProperty('code', [ref]$code) -and
                    $code.ValueKind -eq [Text.Json.JsonValueKind]::String -and
                    -not [string]::IsNullOrWhiteSpace($code.GetString())) {
                    $errorJson = $factoryError.GetRawText()
                    if ($errorJson.Contains($env:MIRA_1C_CONNECTION, [StringComparison]::Ordinal) -or
                        $errorJson -match '(?i)(?:pwd|password|usr|srvr|ref)\s*=') { throw 'unsafe factory error' }
                    $results.Add('{"error":' + $errorJson + '}')
                    continue
                }
                throw 'factory result failure'
            }
            $wrapped = [Text.Json.JsonElement]::new()
            if ($value.ValueKind -eq [Text.Json.JsonValueKind]::Object -and
                $value.TryGetProperty('value', [ref]$wrapped)) { $value = $wrapped }
            $results.Add($value.GetRawText())
        }
        finally {
            $document.Dispose()
        }
    }
    [Console]::Out.WriteLine('{"results":[' + [string]::Join(',', $results) + ']}')
}
catch {
    # Сообщения COM и JSON могут содержать данные или строку подключения.
    [Console]::Error.WriteLine('MIRA_DIAG: ' + $diagnostic)
    exit 1
}
