# Creates "Studio Server" shortcuts on your Desktop and in the Start menu.
# Run it through create_desktop_shortcut.bat (double-click that file).
param([string]$Folder)

$Folder = (Resolve-Path $Folder).Path
$pythonw = Join-Path $Folder ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $pythonw)) {
    # The server copy shares the normal Studio's Python environment
    $pythonw = Join-Path (Split-Path $Folder -Parent) "ai_video_pipeline\.venv\Scripts\pythonw.exe"
}
$script = Join-Path $Folder "studio_app.py"
$icon = Join-Path $Folder "web\studio.ico"

if (-not (Test-Path $pythonw)) {
    Write-Host "Couldn't find $pythonw"
    Write-Host "Make sure this file is inside your ai_video_pipeline folder, next to .venv."
    exit 1
}

$shell = New-Object -ComObject WScript.Shell
$places = @([Environment]::GetFolderPath("Desktop"), [Environment]::GetFolderPath("Programs"))
foreach ($place in $places) {
    $link = $shell.CreateShortcut((Join-Path $place "Studio Server.lnk"))
    $link.TargetPath = $pythonw
    $link.Arguments = '"' + $script + '"'
    $link.WorkingDirectory = $Folder
    $link.IconLocation = $icon + ",0"
    $link.Description = "Studio (Server) - makes the AI clips on your GPU server"
    $link.Save()
    Write-Host "Created" $link.FullName
}
Write-Host ""
Write-Host "Done. Double-click 'Studio Server' on your desktop to open it."
Write-Host "Tip: right-click the Studio icon on the taskbar while it's open and choose 'Pin to taskbar'."
