' BLE Gamepad Bridge - graceful stop
Option Explicit
Dim fso, sh, wmi, procs, p, killed, dir, flag, t, f
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh  = CreateObject("WScript.Shell")
Set wmi = GetObject("winmgmts:\\.\root\cimv2")

dir  = fso.GetParentFolderName(WScript.ScriptFullName)
flag = dir & "\stop.flag"

Function CountRunning()
    Dim ps, q, n
    n = 0
    Set ps = wmi.ExecQuery("SELECT CommandLine FROM Win32_Process WHERE Name='pythonw.exe'")
    For Each q In ps
        If Not IsNull(q.CommandLine) Then
            If InStr(1, q.CommandLine, "jz_bridge.py", vbTextCompare) > 0 Then n = n + 1
        End If
    Next
    CountRunning = n
End Function

If CountRunning() = 0 Then
    sh.Popup "Bridge is not running.", 2, "BLE Gamepad Bridge", 64
    WScript.Quit
End If

Set f = fso.CreateTextFile(flag, True)
f.WriteLine "stop"
f.Close

killed = 0
For t = 1 To 16
    WScript.Sleep 250
    If CountRunning() = 0 Then
        killed = 1
        Exit For
    End If
Next

If fso.FileExists(flag) Then fso.DeleteFile flag

If CountRunning() > 0 Then
    Set procs = wmi.ExecQuery("SELECT ProcessId, CommandLine FROM Win32_Process WHERE Name='pythonw.exe'")
    For Each p In procs
        If Not IsNull(p.CommandLine) Then
            If InStr(1, p.CommandLine, "jz_bridge.py", vbTextCompare) > 0 Then
                On Error Resume Next
                p.Terminate()
                If Err.Number = 0 Then killed = killed + 1
                On Error GoTo 0
            End If
        End If
    Next
End If

If killed > 0 Then
    sh.Popup "Bridge stopped.", 2, "BLE Gamepad Bridge", 64
Else
    sh.Popup "Stop failed. End pythonw.exe in Task Manager.", 2, "BLE Gamepad Bridge", 48
End If
