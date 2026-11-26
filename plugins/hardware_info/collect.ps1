$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$errors = [System.Collections.Generic.List[string]]::new()

function Read-Hardware($className, $properties, $filter = $null) {
    try {
        $parameters = @{ ClassName = $className; ErrorAction = 'Stop' }
        if ($filter) { $parameters.Filter = $filter }
        @(Get-CimInstance @parameters | Select-Object -Property $properties)
    } catch {
        $errors.Add("${className}: $($_.Exception.Message)")
    }
}

$report = [ordered]@{
    computer = @(Read-Hardware 'Win32_ComputerSystem' @('Name', 'Manufacturer', 'Model', 'TotalPhysicalMemory'))
    system = @(Read-Hardware 'Win32_OperatingSystem' @('Caption', 'Version', 'BuildNumber', 'OSArchitecture'))
    cpu = @(Read-Hardware 'Win32_Processor' @('Name', 'Manufacturer', 'NumberOfCores', 'NumberOfLogicalProcessors', 'MaxClockSpeed', 'ProcessorId'))
    gpu = @(Read-Hardware 'Win32_VideoController' @('Name', 'VideoProcessor', 'AdapterRAM', 'DriverVersion', 'PNPDeviceID'))
    memory = @(Read-Hardware 'Win32_PhysicalMemory' @('DeviceLocator', 'Manufacturer', 'PartNumber', 'Capacity', 'Speed', 'ConfiguredClockSpeed', 'SerialNumber'))
    disks = @(Read-Hardware 'Win32_DiskDrive' @('Model', 'Size', 'InterfaceType', 'MediaType', 'SerialNumber'))
    board = @(Read-Hardware 'Win32_BaseBoard' @('Manufacturer', 'Product', 'SerialNumber'))
    bios = @(Read-Hardware 'Win32_BIOS' @('Manufacturer', 'SMBIOSBIOSVersion', 'SerialNumber'))
    identity = @(Read-Hardware 'Win32_ComputerSystemProduct' @('UUID'))
    network = @(Read-Hardware 'Win32_NetworkAdapter' @('Name', 'MACAddress', 'NetEnabled', 'Speed') 'PhysicalAdapter = True')
}
$report.errors = @($errors.ToArray())
$report | ConvertTo-Json -Depth 5 -Compress
