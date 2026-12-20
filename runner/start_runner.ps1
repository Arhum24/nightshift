$ErrorActionPreference = "Stop"
Set-Location "C:\NightShift\runner"
& "C:\NightShift\runner\.venv\Scripts\python.exe" "C:\NightShift\runner\deploy_runner.py"
