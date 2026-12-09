' Starts Jarvis in the background, without a console window.
' Pass -Minimized to start with Jarvis's window minimised (used when Windows starts).
Set sh = CreateObject("WScript.Shell")
dir = CreateObject("Scripting.FileSystemObject").GetParentFolderName(WScript.ScriptFullName)
args = ""
If WScript.Arguments.Count > 0 Then args = " " & WScript.Arguments(0)
sh.Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & dir & "\jarvis-app.ps1""" & args, 0, False
