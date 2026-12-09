$s = "d:\projectIndividu\ctp-research-tmp\agents-telegram\scripts\mkvenv.ps1"
$p = "d:\projectIndividu\ctp-research-tmp\agents-telegram\pins.txt"
powershell -NoProfile -ExecutionPolicy Bypass -File $s tools "pip-audit==2.10.1"
powershell -NoProfile -ExecutionPolicy Bypass -File $s base -r $p
powershell -NoProfile -ExecutionPolicy Bypass -File $s genai -r $p "google-genai==3.8.0"
powershell -NoProfile -ExecutionPolicy Bypass -File $s pydai -r $p "pydantic-ai-slim[google]==2.80.0"
"GROUP A DONE"
