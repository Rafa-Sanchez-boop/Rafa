"""Run the existing Rafa process and an independently disableable study process."""
import logging
import os
import signal
import subprocess
import sys
import time

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("rafa-trader-supervisor")
stopping = False

def stop(signum, frame):
    global stopping
    stopping = True

def main():
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    core = subprocess.Popen([sys.executable, "-u", "kalshi_bot.py"])
    study = None
    paper = None
    paper_retry = 0
    retry_at = 0
    try:
        while not stopping:
            if core.poll() is not None:
                log.error("Rafa exited with code %s", core.returncode)
                return core.returncode or 1
            enabled = os.getenv("RAFA_TRADER_STUDY_ENABLED", "1").lower() in ("1","true","yes")
            if not enabled and study and study.poll() is None:
                study.terminate()
                try:
                    study.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    study.kill()
                study = None
            if enabled and (study is None or study.poll() is not None) and time.monotonic() >= retry_at:
                try:
                    study = subprocess.Popen([sys.executable, "-u", "rafa_trader_study.py"])
                    log.info("Independent trader study process started")
                except OSError:
                    log.exception("Could not start study")
                retry_at = time.monotonic() + 60
            paper_enabled = os.getenv('RAFA_AUTO_KALSHI_ENABLED', '1').lower() in ('1','true','yes')
            if not paper_enabled and paper and paper.poll() is None:
                paper.terminate()
                try: paper.wait(timeout=10)
                except subprocess.TimeoutExpired: paper.kill()
                paper = None
            if paper_enabled and (paper is None or paper.poll() is not None) and time.monotonic() >= paper_retry:
                try:
                    paper = subprocess.Popen([sys.executable, '-u', 'rafa_auto_kalshi.py'])
                    log.info('Independent Rafa Auto Kalshi PAPER started')
                except OSError:
                    log.exception('Could not start independent paper process')
                paper_retry = time.monotonic() + 60
            time.sleep(2)
    finally:
        for child in (paper, study, core):
            if child and child.poll() is None:
                child.terminate()
        for child in (paper, study, core):
            if child and child.poll() is None:
                try:
                    child.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    child.kill()
    return 0

if __name__ == "__main__":
    sys.exit(main())
