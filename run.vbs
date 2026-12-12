' Quiet source launcher; run.cmd remains the terminal/debug entry.
Option Explicit
Dim shell, fso, root, pythonw, command, i
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
root = fso.GetParentFolderName(WScript.ScriptFullName)
pythonw = fso.BuildPath(root, ".venv\Scripts\pythonw.exe")
If Not fso.FileExists(pythonw) Then
    MsgBox "Project .venv\Scripts\pythonw.exe is missing. See docs\DEVELOPMENT.md.", vbCritical, "ADOFAI GO"
    WScript.Quit 1
End If
command = Quote(pythonw) & " " & Quote(fso.BuildPath(root, "tools\gui_launch.pyw")) & " --app"
For i = 0 To WScript.Arguments.Count - 1
    command = command & " " & Quote(WScript.Arguments(i))
Next
shell.CurrentDirectory = root
shell.Environment("PROCESS")("PYTHONHOME") = ""
shell.Environment("PROCESS")("__PYVENV_LAUNCHER__") = ""
shell.Run command, 1, False

Function Quote(value)
    Dim result, slashes, pos, ch
    result = Chr(34)
    slashes = 0
    For pos = 1 To Len(value)
        ch = Mid(value, pos, 1)
        If ch = "\" Then
            slashes = slashes + 1
        Else
            If ch = Chr(34) Then
                result = result & String(slashes * 2 + 1, "\") & ch
            Else
                result = result & String(slashes, "\") & ch
            End If
            slashes = 0
        End If
    Next
    Quote = result & String(slashes * 2, "\") & Chr(34)
End Function
