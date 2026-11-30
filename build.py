"""Install OCR with headless OpenCV instead of the desktop dependency."""
import subprocess
import sys
subprocess.run([sys.executable,'-m','pip','install','-r','requirements.txt'],check=True)
subprocess.run([sys.executable,'-m','pip','install','--no-deps','rapidocr-onnxruntime==1.4.4'],check=True)
subprocess.run([sys.executable,'-c','from rapidocr_onnxruntime import RapidOCR; RapidOCR(intra_op_num_threads=1,inter_op_num_threads=1); print("OCR models ready")'],check=True)
