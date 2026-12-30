' BLE Gamepad Bridge - one-click background launcher
Option Explicit
Dim fso, sh, dir, pyw, script, logf, exec, out
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh  = CreateObject("WScript.Shell")

dir    = fso.GetParentFolderName(WScript.ScriptFullName)
script = dir & "\jz_bridge.py"
logf   = dir & "\jz_bridge.log"

' Locate pythonw.exe from PATH
pyw = "pythonw.exe"
On Error Resume Next
Set exec = sh.Exec("cmd /c where pythonw")
If Err.Number = 0 Then
    out = Trim(exec.StdOut.ReadAll())
    If Len(out) > 0 Then pyw = Split(out, vbCrLf)(0)
End If
Err.Clear
On Error GoTo 0

Dim wmi, procs, p, running
running = False
Set wmi = GetObject("winmgmts:\\.\root\cimv2")
Set procs = wmi.ExecQuery("SELECT CommandLine FROM Win32_Process WHERE Name='pythonw.exe'")
For Each p In procs
    If Not IsNull(p.CommandLine) Then
        If InStr(1, p.CommandLine, "jz_bridge.py", vbTextCompare) > 0 Then running = True
    End If
Next

If running Then
    sh.Popup "Bridge is already running (right-click the tray icon to exit).", 2, "BLE Gamepad Bridge", 64
Else
    sh.CurrentDirectory = dir
    sh.Run """" & pyw & """ """ & script & """ --log """ & logf & """", 0, False
    sh.Popup "Bridge started. Check the tray icon for status.", 2, "BLE Gamepad Bridge", 64
End If
