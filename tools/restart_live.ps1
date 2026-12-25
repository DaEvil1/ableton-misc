# Restart Live unattended: end it, start it, answer "recover your work?" with No
# (posted straight to the dialog, which works with the PC locked), wait for LiveProbe.
# It ends Live WITHOUT SAVING: check for an unsaved set first. -NoKill only starts Live.
param([switch]$NoKill)
$exe = 'C:\ProgramData\Ableton\Live 12 Standard\Program\Ableton Live 12 Standard.exe'
# the log of the Live version used last (Live updates itself, which moves it)
$log = Get-ChildItem "$env:APPDATA\Ableton\Live *\Preferences\Log.txt" |
    Sort-Object LastWriteTime | Select-Object -Last 1 -ExpandProperty FullName
$ready = "$env:TEMP\FirstLoopProbe\ready.json"
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class RL {
  [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] public static extern bool ScreenToClient(IntPtr h, ref POINT p);
  public struct POINT { public int X, Y; }
}
'@
[RL]::SetProcessDPIAware() | Out-Null

function Find-Button($procId, $name) {
    $root = [System.Windows.Automation.AutomationElement]::RootElement
    $cond = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ProcessIdProperty, $procId)
    $byName = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, $name)
    foreach ($w in $root.FindAll([System.Windows.Automation.TreeScope]::Children, $cond)) {
        $b = $w.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $byName)
        if ($b) { return @($w, $b) }
    }
    return $null
}

function Click-Button($win, $btn) {
    $h = [IntPtr]$win.Current.NativeWindowHandle
    $r = $btn.Current.BoundingRectangle
    $pt = New-Object RL+POINT
    $pt.X = [int]($r.X + $r.Width / 2); $pt.Y = [int]($r.Y + $r.Height / 2)
    [RL]::ScreenToClient($h, [ref]$pt) | Out-Null
    $l = [IntPtr](($pt.Y -shl 16) -bor ($pt.X -band 0xFFFF))
    [RL]::PostMessage($h, 0x0200, [IntPtr]0, $l) | Out-Null
    Start-Sleep -Milliseconds 100
    [RL]::PostMessage($h, 0x0201, [IntPtr]1, $l) | Out-Null
    Start-Sleep -Milliseconds 100
    [RL]::PostMessage($h, 0x0202, [IntPtr]0, $l) | Out-Null
}

if (-not $NoKill) {
    Get-Process -Name 'Ableton Live 12 Standard' -ErrorAction SilentlyContinue | Stop-Process -Force
    Start-Sleep -Seconds 4
}
$t0 = Get-Date
Start-Process -FilePath $exe
$answered = $false
while (((Get-Date) - $t0).TotalSeconds -lt 180) {
    if ((Test-Path $ready) -and (Get-Item $ready).LastWriteTime -gt $t0) {
        "LiveProbe up after {0:N0} s" -f ((Get-Date) - $t0).TotalSeconds
        exit 0
    }
    $p = Get-Process -Name 'Ableton Live 12 Standard' -ErrorAction SilentlyContinue
    if ($p -and -not $answered) {
        $found = Find-Button $p.Id 'No'
        if ($found) {
            $text = $found[0].FindFirst([System.Windows.Automation.TreeScope]::Descendants,
                (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Text)))
            "dialog: " + $text.Current.Name
            if ($text.Current.Name -like '*recover your work*') {
                Click-Button $found[0] $found[1]
                $answered = $true
                'answered No'
            }
        }
    }
    Start-Sleep -Seconds 2
}
'LiveProbe did not come up in 180 s'
Get-Content $log -Tail 300 | Select-String 'Message Box' | Select-Object -Last 3 | ForEach-Object { $_.Line }
exit 1

