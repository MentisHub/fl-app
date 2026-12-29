<#
.SYNOPSIS
Durable Windows physical resource sampler for one experiment run.

.DESCRIPTION
Collection is owned by a detached local collector process, never by the SSH
transport: Start only asks the local CIM provider to create the collector and
acknowledges the returned process ID, while the collector itself writes the
sample output to disk. Every action prints exactly one compressed JSON record to
stdout. Failures write an error to stderr and exit non-zero.

Actions:
  Prepare  create the run directory and report it.
  Start    create the detached collector process for this run.
  Collect  write samples.jsonl; executed by the detached collector, not by the
           coordinator over SSH.
  Status   report the collector lifecycle state recorded in status.json.
  Read     read one bounded byte window of samples.jsonl.
  Stop     write the stop marker, which persists until Cleanup.
  Cleanup  delete the run artifacts once the collector is confirmed stopped.

Exit codes: 0 after a completed action and after a collector stopped by request,
2 after a collector reached the sample limit (mirrors the Linux collector), and
1 after a failure, which writes an error to stderr and no protocol record.

Run identity is the ExperimentId and NodeLabel pair. The run directory defaults
to %LOCALAPPDATA%\MentisHub\ResourceSamples\<experiment>; -RunDirectory pins a
different absolute path inside that root, for example one directory per node,
and avoids depending on the environment the detached collector inherits.

Owned files inside the run directory:
  samples.jsonl    exclusive UTF-8 without BOM, one record per line, flushed
                   per record, at most 1200 records at 5000 ms intervals
  status.json      atomically replaced collector status
  stop             persistent stop marker
  status.json.tmp  transient atomic-replacement file

status.json and Status JSON:
  schema_version, experiment_id, node_label, resource_scope, pid,
  process_start_identity, state, completion_reason, sample_count, length_bytes
  and, for a terminal state with a closed sample file, sha256.
  state is running, stopped, error, or exited. completion_reason is null while
  running, stop_requested or sample_limit_reached for stopped, collector_error
  for error, and null for exited, which means the collector vanished without
  sealing its own terminal record.
  process_start_identity is an opaque win32_creation_ticks token; Status compares
  it with the live process before reporting running, so a recycled process id
  cannot keep a dead collector alive.

Read JSON:
  schema_version, experiment_id, node_label, resource_scope, offset,
  next_offset, length_bytes (snapshot), data_base64 (at most 262144 bytes).
#>

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('Prepare', 'Start', 'Collect', 'Status', 'Read', 'Stop', 'Cleanup')]
    [string] $Action,

    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[a-z0-9][a-z0-9_-]{0,127}$')]
    [string] $ExperimentId,

    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[a-z0-9][a-z0-9-]{0,31}$')]
    [string] $NodeLabel,

    [string] $RunDirectory,

    [long] $Offset = 0,

    [int] $Limit = 262144
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$resourceScope = 'windows_physical'
$intervalMilliseconds = 5000
$maximumSamples = 1200
$maximumReadBytes = 262144
$sampleFileName = 'samples.jsonl'
$statusFileName = 'status.json'
$stopFileName = 'stop'
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)

function Get-GpuSample {
    $command = Get-Command 'nvidia-smi.exe' -ErrorAction SilentlyContinue
    if (-not $command) {
        return @{ status = 'unsupported_query'; devices = @() }
    }
    $processInfo = New-Object System.Diagnostics.ProcessStartInfo
    $processInfo.FileName = $command.Source
    $processInfo.Arguments = '--query-gpu=index,utilization.gpu,memory.used,memory.total --format=csv,noheader,nounits'
    $processInfo.UseShellExecute = $false
    $processInfo.CreateNoWindow = $true
    $processInfo.RedirectStandardOutput = $true
    $process = New-Object System.Diagnostics.Process
    $process.StartInfo = $processInfo
    try {
        if (-not $process.Start()) {
            return @{ status = 'read_error'; devices = @() }
        }
        if (-not $process.WaitForExit(3000)) {
            $process.Kill()
            return @{ status = 'read_error'; devices = @() }
        }
        $stdout = $process.StandardOutput.ReadToEnd()
        if ($process.ExitCode -ne 0) {
            return @{ status = 'read_error'; devices = @() }
        }
        $devices = @()
        foreach ($line in ($stdout -split "`r?`n")) {
            if ([string]::IsNullOrWhiteSpace($line)) { continue }
            $fields = @($line.Split(',') | ForEach-Object { $_.Trim() })
            if ($fields.Count -ne 4) { continue }
            $index = 0
            $util = 0.0
            $used = 0.0
            $total = 0.0
            if ([int]::TryParse($fields[0], [ref] $index) -and
                [double]::TryParse($fields[1], [Globalization.NumberStyles]::Float,
                    [Globalization.CultureInfo]::InvariantCulture, [ref] $util) -and
                [double]::TryParse($fields[2], [Globalization.NumberStyles]::Float,
                    [Globalization.CultureInfo]::InvariantCulture, [ref] $used) -and
                [double]::TryParse($fields[3], [Globalization.NumberStyles]::Float,
                    [Globalization.CultureInfo]::InvariantCulture, [ref] $total)) {
                $devices += [ordered]@{
                    index = $index
                    utilization_ratio = $util / 100.0
                    memory_used_bytes = $used * 1048576.0
                    memory_total_bytes = $total * 1048576.0
                }
            }
        }
        if ($devices.Count -eq 0) {
            return @{ status = 'read_error'; devices = @() }
        }
        return @{ status = 'present'; devices = $devices }
    }
    catch {
        return @{ status = 'read_error'; devices = @() }
    }
    finally {
        $process.Dispose()
    }
}

function Get-Snapshot([long] $Sequence) {
    $capturedAt = [DateTime]::UtcNow.ToString('o')
    $captureClock = [System.Diagnostics.Stopwatch]::StartNew()
    $sampleErrors = @()
    $cpuRatio = $null
    $memoryAvailable = $null
    $memoryTotal = $null
    $networkReceive = [long] 0
    $networkTransmit = [long] 0
    $networkAdapterCount = 0
    $diskRead = $null
    $diskWrite = $null
    $diskBusyRatio = $null
    $diskIdlePercentRaw = $null

    try {
        $cpu = @(Get-CimInstance -ClassName Win32_PerfFormattedData_PerfOS_Processor |
            Where-Object { $_.Name -eq '_Total' } | Select-Object -First 1)
        if ($cpu.Count -ne 1) { throw 'cpu_unavailable' }
        $cpuRatio = [double] $cpu[0].PercentProcessorTime / 100.0
    }
    catch { $sampleErrors += 'cpu_unavailable' }

    try {
        $memory = Get-CimInstance -ClassName Win32_OperatingSystem
        if (-not $memory -or [double] $memory.TotalVisibleMemorySize -le 0) {
            throw 'memory_unavailable'
        }
        $memoryAvailable = [double] $memory.FreePhysicalMemory * 1024.0
        $memoryTotal = [double] $memory.TotalVisibleMemorySize * 1024.0
    }
    catch { $sampleErrors += 'memory_unavailable' }

    try {
        $adapters = @(Get-NetAdapter -Physical -ErrorAction Stop |
            Where-Object { $_.Status -eq 'Up' })
        foreach ($adapter in $adapters) {
            $stats = Get-NetAdapterStatistics -Name $adapter.Name -ErrorAction Stop
            $networkReceive += [long] $stats.ReceivedBytes
            $networkTransmit += [long] $stats.SentBytes
            $networkAdapterCount += 1
        }
        if ($networkAdapterCount -eq 0) { throw 'network_unavailable' }
    }
    catch {
        $sampleErrors += 'network_unavailable'
        $networkReceive = $null
        $networkTransmit = $null
    }

    try {
        $disks = @(Get-CimInstance -ClassName Win32_PerfFormattedData_PerfDisk_PhysicalDisk |
            Where-Object { $_.Name -ne '_Total' })
        if ($disks.Count -eq 0) { throw 'disk_unavailable' }
        $diskRead = [long] (($disks | Measure-Object -Property DiskReadBytesPersec -Sum).Sum)
        $diskWrite = [long] (($disks | Measure-Object -Property DiskWriteBytesPersec -Sum).Sum)
        foreach ($disk in $disks) {
            if ($null -eq $disk.PercentIdleTime) { throw 'disk_unavailable' }
            $idle = [double] $disk.PercentIdleTime
            if ([double]::IsNaN($idle) -or [double]::IsInfinity($idle) -or $idle -lt 0) {
                throw 'disk_unavailable'
            }
        }
        $diskIdlePercentRaw = [double] (($disks | Measure-Object -Property PercentIdleTime -Minimum).Minimum)
        # PDH's default percentage formatting caps valid idle estimates at 100.
        $diskBusyRatio = 1.0 - [Math]::Min(100.0, $diskIdlePercentRaw) / 100.0
    }
    catch { $sampleErrors += 'disk_unavailable' }

    $gpu = Get-GpuSample
    if ($gpu.status -eq 'read_error') { $sampleErrors += 'gpu_read_error' }
    $samplerProcess = Get-Process -Id $PID
    return [ordered]@{
        schema_version = 1
        experiment_id = $ExperimentId.ToLowerInvariant()
        node_label = $NodeLabel
        resource_scope = 'windows_physical'
        sequence = $Sequence
        captured_at_utc = $capturedAt
        capture_duration_seconds = $captureClock.Elapsed.TotalSeconds
        cpu_usage_ratio = $cpuRatio
        memory_available_bytes = $memoryAvailable
        memory_total_bytes = $memoryTotal
        network_receive_bytes_total = $networkReceive
        network_transmit_bytes_total = $networkTransmit
        physical_network_adapter_count = $networkAdapterCount
        disk_read_bytes_per_second = $diskRead
        disk_write_bytes_per_second = $diskWrite
        disk_busy_ratio = $diskBusyRatio
        disk_idle_percent_raw = $diskIdlePercentRaw
        gpu_status = $gpu.status
        gpu_devices = $gpu.devices
        sampler_process = [ordered]@{
            cpu_seconds_total = $samplerProcess.TotalProcessorTime.TotalSeconds
            memory_rss_bytes = $samplerProcess.WorkingSet64
        }
        sample_errors = $sampleErrors
    }
}

function Get-SamplerRoot {
    $localAppData = $env:LOCALAPPDATA
    if ([string]::IsNullOrWhiteSpace($localAppData)) {
        # Detached CIM children do not inherit the user's profile environment.
        $localAppData = [System.Environment]::GetFolderPath(
            [System.Environment+SpecialFolder]::LocalApplicationData)
    }
    if ([string]::IsNullOrWhiteSpace($localAppData)) {
        throw 'the local application data directory is unavailable'
    }
    return [System.IO.Path]::GetFullPath((Join-Path $localAppData 'MentisHub\ResourceSamples')).TrimEnd('\')
}

function Resolve-RunDirectory {
    $root = Get-SamplerRoot
    if ([string]::IsNullOrWhiteSpace($RunDirectory)) {
        return (Join-Path $root $ExperimentId)
    }
    if ($RunDirectory.Contains('"') -or $RunDirectory.Contains('*') -or $RunDirectory.Contains('?') -or
        $RunDirectory.Contains('<') -or $RunDirectory.Contains('>') -or $RunDirectory.Contains('|')) {
        throw 'the run directory contains an unsupported character'
    }
    foreach ($character in $RunDirectory.ToCharArray()) {
        if ([int] $character -lt 32) { throw 'the run directory contains an unsupported character' }
    }
    if (-not [System.IO.Path]::IsPathRooted($RunDirectory)) {
        throw 'the run directory must be an absolute path'
    }
    $resolved = [System.IO.Path]::GetFullPath($RunDirectory).TrimEnd('\')
    $prefix = $root + [System.IO.Path]::DirectorySeparatorChar
    if (-not $resolved.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw 'the run directory must be inside the resource sampler root'
    }
    return $resolved
}

function Assert-RunDirectoryExists {
    param(
        [Parameter(Mandatory = $true)]
        [string] $Path
    )
    if (-not (Test-Path -LiteralPath $Path)) {
        throw 'the run directory does not exist'
    }
    if (-not (Test-Path -LiteralPath $Path -PathType Container)) {
        throw 'the run directory is not a directory'
    }
    $item = Get-Item -LiteralPath $Path -Force
    if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw 'the run directory must not be a reparse point'
    }
}

function Get-ProcessStartIdentity {
    param(
        [Parameter(Mandatory = $true)]
        [int] $ProcessId
    )
    $instance = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction Stop
    if ($null -eq $instance) {
        return $null
    }
    $creationDate = $instance.CreationDate
    if ($creationDate -isnot [DateTime]) {
        $creationDate = [System.Management.ManagementDateTimeConverter]::ToDateTime([string] $creationDate)
    }
    # Keep the token free of date punctuation: ConvertFrom-Json rewrites
    # ISO-like strings into DateTime values, which would corrupt the identity.
    $ticks = $creationDate.ToUniversalTime().Ticks
    return 'win32_creation_ticks:' + $ticks.ToString([System.Globalization.CultureInfo]::InvariantCulture)
}

function Get-HostExecutable {
    try {
        $current = (Get-Process -Id $PID -ErrorAction Stop).Path
    }
    catch {
        $current = $null
    }
    if (-not [string]::IsNullOrWhiteSpace($current)) {
        return $current
    }
    $fallback = Join-Path $PSHOME 'powershell.exe'
    if (Test-Path -LiteralPath $fallback -PathType Leaf) {
        return $fallback
    }
    throw 'the host executable path is unavailable'
}

function Assert-QuotableValue {
    param(
        [Parameter(Mandatory = $true)]
        [string] $Name,
        [Parameter(Mandatory = $true)]
        [string] $Value
    )
    if ([string]::IsNullOrWhiteSpace($Value)) {
        throw "$Name is empty"
    }
    if ($Value.Contains('"') -or $Value.Contains("`r") -or $Value.Contains("`n")) {
        throw "$Name contains an unsupported character"
    }
    if ($Value.EndsWith('\')) {
        throw "$Name ends with a directory separator"
    }
}

function Get-TemporaryPath {
    param(
        [Parameter(Mandatory = $true)]
        [string] $Path
    )
    return $Path + '.tmp'
}

function Write-JsonFile {
    param(
        [Parameter(Mandatory = $true)]
        [string] $Path,
        [Parameter(Mandatory = $true)]
        [string] $Json
    )
    # Replace the destination atomically so a reader never observes a torn record.
    $temporary = Get-TemporaryPath -Path $Path
    [System.IO.File]::WriteAllText($temporary, $Json, $utf8NoBom)
    for ($attempt = 1; $attempt -le 20; $attempt++) {
        try {
            Move-Item -LiteralPath $temporary -Destination $Path -Force -ErrorAction Stop
            return
        }
        catch {
            if ($attempt -eq 20) { throw }
            Start-Sleep -Milliseconds 50
        }
    }
}

function New-StatusJson {
    param(
        [Parameter(Mandatory = $true)]
        [int] $ProcessId,
        [Parameter(Mandatory = $true)]
        [string] $ProcessStartIdentity,
        [Parameter(Mandatory = $true)]
        [string] $State,
        [Parameter(Mandatory = $true)]
        [long] $SampleCount,
        [Parameter(Mandatory = $true)]
        [long] $LengthBytes,
        $CompletionReason = $null,
        $Sha256 = $null
    )
    $record = [ordered]@{
        schema_version = 1
        experiment_id = $ExperimentId
        node_label = $NodeLabel
        resource_scope = $resourceScope
        pid = $ProcessId
        process_start_identity = $ProcessStartIdentity
        state = $State
        completion_reason = $CompletionReason
        sample_count = $SampleCount
        length_bytes = $LengthBytes
    }
    if (-not [string]::IsNullOrWhiteSpace([string] $Sha256)) {
        $record['sha256'] = ([string] $Sha256).ToLowerInvariant()
    }
    return ($record | ConvertTo-Json -Compress)
}

function Read-StatusRecord {
    param(
        [Parameter(Mandatory = $true)]
        [string] $Path
    )
    $raw = [System.IO.File]::ReadAllText($Path, [System.Text.Encoding]::UTF8)
    try {
        $record = $raw | ConvertFrom-Json
    }
    catch {
        throw 'the collector status is malformed'
    }
    if ($null -eq $record -or $record -isnot [System.Management.Automation.PSCustomObject]) {
        throw 'the collector status is malformed'
    }
    $names = @($record.PSObject.Properties.Name)
    foreach ($name in @('schema_version', 'experiment_id', 'node_label', 'resource_scope', 'pid',
            'process_start_identity', 'state', 'completion_reason', 'sample_count', 'length_bytes')) {
        if ($names -notcontains $name) {
            throw "the collector status is missing $name"
        }
    }
    if ([int] $record.schema_version -ne 1) {
        throw 'the collector status schema version is unsupported'
    }
    if ([string] $record.experiment_id -ne $ExperimentId) {
        throw 'the collector status experiment does not match'
    }
    if ([string] $record.node_label -ne $NodeLabel) {
        throw 'the collector status node does not match'
    }
    if ([string] $record.resource_scope -ne $resourceScope) {
        throw 'the collector status resource scope is unsupported'
    }
    $state = [string] $record.state
    if (@('running', 'stopped', 'error', 'exited') -notcontains $state) {
        throw 'the collector status state is invalid'
    }
    $reason = $null
    if ($null -ne $record.completion_reason) {
        $reason = [string] $record.completion_reason
    }
    if ($state -eq 'running') {
        if ($null -ne $reason) { throw 'the collector status completion reason is invalid' }
    }
    elseif ($state -eq 'stopped') {
        if (@('stop_requested', 'sample_limit_reached') -notcontains $reason) {
            throw 'the collector status completion reason is invalid'
        }
    }
    elseif ($state -eq 'error') {
        if ($reason -ne 'collector_error') {
            throw 'the collector status completion reason is invalid'
        }
    }
    elseif ($null -ne $reason) {
        throw 'the collector status completion reason is invalid'
    }
    if ([int] $record.pid -lt 1) {
        throw 'the collector status process id is invalid'
    }
    if ([string]::IsNullOrWhiteSpace([string] $record.process_start_identity)) {
        throw 'the collector status process identity is invalid'
    }
    if ([long] $record.sample_count -lt 0) {
        throw 'the collector status sample count is invalid'
    }
    if ([long] $record.length_bytes -lt 0) {
        throw 'the collector status length is invalid'
    }
    if ($state -ne 'running' -and $names -contains 'sha256' -and $null -ne $record.sha256 -and
        [string] $record.sha256 -notmatch '^[0-9a-fA-F]{64}$') {
        throw 'the collector status digest is invalid'
    }
    return $record
}

function Get-StatusResponseJson {
    param(
        [Parameter(Mandatory = $true)]
        $Record
    )
    $completionReason = $null
    if ($null -ne $Record.completion_reason) {
        $completionReason = [string] $Record.completion_reason
    }
    $response = [ordered]@{
        schema_version = 1
        experiment_id = [string] $Record.experiment_id
        node_label = [string] $Record.node_label
        resource_scope = [string] $Record.resource_scope
        pid = [int] $Record.pid
        process_start_identity = [string] $Record.process_start_identity
        state = [string] $Record.state
        completion_reason = $completionReason
        sample_count = [long] $Record.sample_count
        length_bytes = [long] $Record.length_bytes
    }
    if ($null -ne $Record.PSObject.Properties['sha256'] -and $null -ne $Record.sha256) {
        $response['sha256'] = [string] $Record.sha256
    }
    return ($response | ConvertTo-Json -Compress)
}

function Get-SampleLength {
    param(
        [Parameter(Mandatory = $true)]
        [string] $Path
    )
    if (Test-Path -LiteralPath $Path -PathType Leaf) {
        return [long] (Get-Item -LiteralPath $Path).Length
    }
    return [long] 0
}

function Get-SampleDigest {
    param(
        [Parameter(Mandatory = $true)]
        [string] $Path
    )
    if (Test-Path -LiteralPath $Path -PathType Leaf) {
        return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
    }
    return $null
}

function Measure-CompleteRecords {
    param(
        [Parameter(Mandatory = $true)]
        [string] $Path
    )
    # Every flushed record ends with a line feed, so the newline count is the
    # number of complete records even when the writer was killed mid-record.
    $stream = [System.IO.File]::Open($Path, [System.IO.FileMode]::Open,
        [System.IO.FileAccess]::Read, [System.IO.FileShare]::ReadWrite)
    try {
        $buffer = New-Object byte[] 65536
        $records = [long] 0
        while (($read = $stream.Read($buffer, 0, $buffer.Length)) -gt 0) {
            for ($index = 0; $index -lt $read; $index++) {
                if ($buffer[$index] -eq 10) { $records += 1 }
            }
        }
        return $records
    }
    finally {
        $stream.Dispose()
    }
}

switch ($Action) {
    'Prepare' {
        $runPath = Resolve-RunDirectory
        if (Test-Path -LiteralPath $runPath) {
            throw 'the run directory already exists for this experiment'
        }
        $null = New-Item -ItemType Directory -Path $runPath
        Assert-RunDirectoryExists -Path $runPath
        [ordered]@{
            ready = $true
            resource_scope = $resourceScope
            directory = $runPath
        } | ConvertTo-Json -Compress
    }
    'Start' {
        $runPath = Resolve-RunDirectory
        Assert-RunDirectoryExists -Path $runPath
        $statusPath = Join-Path $runPath $statusFileName
        if (Test-Path -LiteralPath $statusPath) {
            throw 'a collector already claimed this run directory'
        }
        $scriptPath = $PSCommandPath
        if ([string]::IsNullOrWhiteSpace($scriptPath) -or
            -not (Test-Path -LiteralPath $scriptPath -PathType Leaf)) {
            throw 'the collector script path is unavailable'
        }
        $hostPath = Get-HostExecutable
        Assert-QuotableValue -Name 'the host executable' -Value $hostPath
        Assert-QuotableValue -Name 'the collector script' -Value $scriptPath
        Assert-QuotableValue -Name 'the run directory' -Value $runPath
        $commandLine = @(
            ('"' + $hostPath + '"')
            '-NoProfile'
            '-NonInteractive'
            '-ExecutionPolicy'
            'Bypass'
            '-File'
            ('"' + $scriptPath + '"')
            '-Action'
            'Collect'
            '-ExperimentId'
            $ExperimentId
            '-NodeLabel'
            $NodeLabel
            '-RunDirectory'
            ('"' + $runPath + '"')
        ) -join ' '
        $result = Invoke-CimMethod -ClassName Win32_Process -MethodName 'Create' -Arguments @{
            CommandLine = $commandLine
            CurrentDirectory = $runPath
        }
        if ($null -eq $result -or [int] $result.ReturnValue -ne 0) {
            throw 'the collector process was not created'
        }
        $processId = [int] $result.ProcessId
        if ($processId -le 0) {
            throw 'the collector process was not created'
        }
        # The process id is an acknowledgement only; survival is proven by
        # matching samples recorded after the coordinator disconnects.
        [ordered]@{
            launched = $true
            pid = $processId
            resource_scope = $resourceScope
            directory = $runPath
        } | ConvertTo-Json -Compress
    }
    'Collect' {
        $runPath = Resolve-RunDirectory
        Assert-RunDirectoryExists -Path $runPath
        $samplesPath = Join-Path $runPath $sampleFileName
        $statusPath = Join-Path $runPath $statusFileName
        $stopPath = Join-Path $runPath $stopFileName
        if (Test-Path -LiteralPath $statusPath) {
            throw 'a collector already claimed this run directory'
        }
        if (Test-Path -LiteralPath $samplesPath) {
            throw 'the sample output already exists for this run'
        }
        $identity = Get-ProcessStartIdentity -ProcessId $PID
        if ([string]::IsNullOrWhiteSpace($identity)) {
            throw 'the collector process identity is unavailable'
        }
        Write-JsonFile -Path $statusPath -Json (New-StatusJson -ProcessId $PID `
                -ProcessStartIdentity $identity -State 'running' -SampleCount 0 -LengthBytes 0)

        $writer = $null
        $sequence = [long] 0
        $failure = $null
        $completionReason = $null
        $terminalState = $null
        try {
            $stream = [System.IO.File]::Open($samplesPath, [System.IO.FileMode]::CreateNew,
                [System.IO.FileAccess]::Write, [System.IO.FileShare]::Read)
            $writer = New-Object System.IO.StreamWriter($stream, $utf8NoBom, 65536)
            $writer.NewLine = "`n"
            $clock = [System.Diagnostics.Stopwatch]::StartNew()
            $nextTickMilliseconds = [long] 0
            while ($sequence -lt $maximumSamples -and
                -not (Test-Path -LiteralPath $stopPath -PathType Leaf)) {
                $nextTickMilliseconds += $intervalMilliseconds
                $snapshot = Get-Snapshot $sequence
                $writer.WriteLine(($snapshot | ConvertTo-Json -Depth 6 -Compress))
                $writer.Flush()
                $sequence += 1
                Write-JsonFile -Path $statusPath -Json (New-StatusJson -ProcessId $PID `
                        -ProcessStartIdentity $identity -State 'running' -SampleCount $sequence `
                        -LengthBytes ([long] $writer.BaseStream.Length))
                $remainingMilliseconds = $nextTickMilliseconds - $clock.ElapsedMilliseconds
                if ($remainingMilliseconds -gt 0) {
                    Start-Sleep -Milliseconds $remainingMilliseconds
                }
                else {
                    $nextTickMilliseconds = $clock.ElapsedMilliseconds
                }
            }
            if ($sequence -ge $maximumSamples) {
                $completionReason = 'sample_limit_reached'
            }
            else {
                $completionReason = 'stop_requested'
            }
            $terminalState = 'stopped'
        }
        catch {
            $failure = $_
            $completionReason = 'collector_error'
            $terminalState = 'error'
        }
        finally {
            if ($null -ne $writer) {
                try { $writer.Dispose() } catch { }
            }
        }
        # The sample file is closed now, so the terminal record may be sealed.
        if ($null -ne $failure) {
            try {
                Write-JsonFile -Path $statusPath -Json (New-StatusJson -ProcessId $PID `
                        -ProcessStartIdentity $identity -State 'error' -CompletionReason $completionReason `
                        -SampleCount $sequence -LengthBytes (Get-SampleLength -Path $samplesPath) `
                        -Sha256 (Get-SampleDigest -Path $samplesPath))
            }
            catch { }
            throw $failure
        }
        Write-JsonFile -Path $statusPath -Json (New-StatusJson -ProcessId $PID `
                -ProcessStartIdentity $identity -State $terminalState -CompletionReason $completionReason `
                -SampleCount $sequence -LengthBytes (Get-SampleLength -Path $samplesPath) `
                -Sha256 (Get-SampleDigest -Path $samplesPath))
        if ($completionReason -eq 'sample_limit_reached') {
            # Mirrors the Linux collector's exit code; the seal is the evidence.
            exit 2
        }
    }
    'Status' {
        $runPath = Resolve-RunDirectory
        Assert-RunDirectoryExists -Path $runPath
        $statusPath = Join-Path $runPath $statusFileName
        if (-not (Test-Path -LiteralPath $statusPath -PathType Leaf)) {
            throw 'the collector status is unavailable'
        }
        $record = Read-StatusRecord -Path $statusPath
        if ($record.state -eq 'running') {
            $liveIdentity = Get-ProcessStartIdentity -ProcessId ([int] $record.pid)
            if ($liveIdentity -ne [string] $record.process_start_identity) {
                # The collector may have sealed its terminal record while the
                # process query was in flight. Never overwrite that newer seal.
                $latestRecord = Read-StatusRecord -Path $statusPath
                if ($latestRecord.pid -ne $record.pid -or
                    $latestRecord.process_start_identity -ne $record.process_start_identity) {
                    throw 'the collector status identity changed'
                }
                if ($latestRecord.state -ne 'running') {
                    Get-StatusResponseJson -Record $latestRecord
                    break
                }
                # The recorded incarnation is gone, so the sample file can no
                # longer change: seal the highest evidence once, then report it.
                $samplesPath = Join-Path $runPath $sampleFileName
                $sampleCount = [long] 0
                $lengthBytes = [long] 0
                $digest = $null
                if (Test-Path -LiteralPath $samplesPath -PathType Leaf) {
                    $lengthBytes = Get-SampleLength -Path $samplesPath
                    $sampleCount = Measure-CompleteRecords -Path $samplesPath
                    $digest = Get-SampleDigest -Path $samplesPath
                }
                Write-JsonFile -Path $statusPath -Json (New-StatusJson `
                        -ProcessId ([int] $record.pid) `
                        -ProcessStartIdentity ([string] $record.process_start_identity) `
                        -State 'exited' -SampleCount $sampleCount -LengthBytes $lengthBytes -Sha256 $digest)
                $record = Read-StatusRecord -Path $statusPath
            }
        }
        Get-StatusResponseJson -Record $record
    }
    'Read' {
        $runPath = Resolve-RunDirectory
        Assert-RunDirectoryExists -Path $runPath
        if ($Offset -lt 0) {
            throw 'the offset must not be negative'
        }
        if ($Limit -lt 1 -or $Limit -gt $maximumReadBytes) {
            throw "the limit must be between 1 and $maximumReadBytes bytes"
        }
        $samplesPath = Join-Path $runPath $sampleFileName
        if (-not (Test-Path -LiteralPath $samplesPath -PathType Leaf)) {
            throw 'the sample output is unavailable'
        }
        $stream = [System.IO.File]::Open($samplesPath, [System.IO.FileMode]::Open,
            [System.IO.FileAccess]::Read, [System.IO.FileShare]::ReadWrite)
        try {
            $length = $stream.Length
            if ($Offset -gt $length) {
                throw 'the offset is beyond the sample output'
            }
            $count = [Math]::Min([long] $Limit, $length - $Offset)
            $null = $stream.Seek($Offset, [System.IO.SeekOrigin]::Begin)
            $buffer = New-Object byte[] ([int] $count)
            $read = 0
            while ($read -lt $count) {
                $chunk = $stream.Read($buffer, $read, [int] ($count - $read))
                if ($chunk -le 0) { break }
                $read += $chunk
            }
            [ordered]@{
                schema_version = 1
                experiment_id = $ExperimentId
                node_label = $NodeLabel
                resource_scope = $resourceScope
                offset = $Offset
                next_offset = $Offset + $read
                length_bytes = $length
                data_base64 = [System.Convert]::ToBase64String($buffer, 0, $read)
            } | ConvertTo-Json -Compress
        }
        finally {
            $stream.Dispose()
        }
    }
    'Stop' {
        $runPath = Resolve-RunDirectory
        Assert-RunDirectoryExists -Path $runPath
        $stopPath = Join-Path $runPath $stopFileName
        [System.IO.File]::WriteAllText($stopPath, "stop`n", [System.Text.Encoding]::ASCII)
        [ordered]@{
            stop_requested = $true
            resource_scope = $resourceScope
        } | ConvertTo-Json -Compress
    }
    'Cleanup' {
        $runPath = Resolve-RunDirectory
        if (-not (Test-Path -LiteralPath $runPath)) {
            [ordered]@{
                cleaned = $true
                removed = @()
                retained = @()
                resource_scope = $resourceScope
            } | ConvertTo-Json -Compress
            return
        }
        Assert-RunDirectoryExists -Path $runPath
        $samplesPath = Join-Path $runPath $sampleFileName
        $statusPath = Join-Path $runPath $statusFileName
        $stopPath = Join-Path $runPath $stopFileName
        $hasStatus = Test-Path -LiteralPath $statusPath -PathType Leaf
        if ((Test-Path -LiteralPath $samplesPath -PathType Leaf) -and -not $hasStatus) {
            throw 'cleanup is refused while sample output has no collector status'
        }
        if ($hasStatus) {
            $record = Read-StatusRecord -Path $statusPath
            if ($record.state -eq 'running') {
                $liveIdentity = Get-ProcessStartIdentity -ProcessId ([int] $record.pid)
                if ($liveIdentity -eq [string] $record.process_start_identity) {
                    throw 'cleanup is refused while the collector is still running'
                }
            }
        }
        $owned = @(
            $samplesPath
            $statusPath
            $stopPath
            (Get-TemporaryPath -Path $statusPath)
        )
        $removed = @()
        foreach ($target in $owned) {
            if (Test-Path -LiteralPath $target -PathType Leaf) {
                Remove-Item -LiteralPath $target -Force
                $removed += (Split-Path -Leaf $target)
            }
        }
        # Never recurse: only remove the directory once nothing else remains.
        $retained = @(Get-ChildItem -LiteralPath $runPath -Force | ForEach-Object { $_.Name })
        $cleaned = $false
        if ($retained.Count -eq 0) {
            try {
                Remove-Item -LiteralPath $runPath -Force
                $cleaned = $true
            }
            catch {
                $cleaned = $false
            }
        }
        [ordered]@{
            cleaned = $cleaned
            removed = $removed
            retained = $retained
            resource_scope = $resourceScope
        } | ConvertTo-Json -Compress
    }
}
