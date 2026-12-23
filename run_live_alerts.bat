@echo off
cd /d C:\NSC
"C:\Users\Admin\AppData\Local\Programs\Python\Python312\python.exe" C:\NSC\nse_live_monitor.py --symbol NIFTY --poll 120 --telegram
pause
