"""開發模式啟動器（開機自啟用）：確保 repo 根喺 sys.path 先入 main。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pcinput.main import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
