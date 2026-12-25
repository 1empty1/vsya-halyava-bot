"""Install the cloud OCR runtime with headless image processing."""
import subprocess
import sys
subprocess.run([sys.executable,'-m','pip','install','-r','requirements.txt'],check=True)
