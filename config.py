import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

# ── Paths ─────────────────────────────────────────────────────────────────────

BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "memory.db"

# ── API Keys ──────────────────────────────────────────────────────────────────

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")

# ── Models ────────────────────────────────────────────────────────────────────

GEMINI_FLASH = "gemini-2.5-flash"       # bulk scanning, planning, test writing
GEMINI_PRO = "gemini-2.5-flash"         # fix generation (use flash if pro quota hit)
GROQ_MODEL = "llama-3.3-70b-versatile"  # independent code review + fallback coder

# ── Agent settings ────────────────────────────────────────────────────────────

MAX_HEAL_ATTEMPTS = 3
MAX_REVIEW_ITERATIONS = 3
DEFAULT_SCAN_HOUR = 2        # 2am daily scan
COMPLEXITY_THRESHOLD = 10
FUNCTION_LENGTH_THRESHOLD = 60
NESTING_DEPTH_THRESHOLD = 4

# ── Validate ──────────────────────────────────────────────────────────────────

def validate():
    """
    Validates that required API keys are present and ensures the data directory exists.
    """
    missing = []
    if not GEMINI_API_KEY:
        missing.append("GEMINI_API_KEY")
    if not GROQ_API_KEY:
        missing.append("GROQ_API_KEY")
    
    # Ensure the data directory exists, as DB_PATH depends on it
    if not DATA_DIR.exists():
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        print(f"[Config] Created data directory: {DATA_DIR}")

    if missing:
        raise EnvironmentError(
            f"Missing API keys: {missing}. "
            f"Add them to a .env file in the project root."
        )

if __name__ == "__main__":
    try:
        validate()
        print("[Config] All API keys present.")
        print(f"[Config] Database path: {DB_PATH}") # Explicitly use DB_PATH
    except EnvironmentError as e:
        print(f"[Config] {e}")