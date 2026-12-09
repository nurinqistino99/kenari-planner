"""Settings from environment variables, with a .env file in the project root loaded first.
Secrets (the API key) live only in .env, which is listed in .gitignore and never committed."""
import os

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


DOTENV_PATH = os.path.join(PROJECT_ROOT, ".env")
LOADED_KEYS = []          # names (not values) read from .env, for start-up diagnostics


def _load_dotenv(path=os.path.join(PROJECT_ROOT, ".env")):
    """Minimal .env reader (KEY=VALUE lines, # comments). Real environment variables win."""
    if not os.path.isfile(path):
        return
    # utf-8-sig: Windows Notepad may add a hidden BOM at the start of the file, which would
    # otherwise become part of the first variable name
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v
                LOADED_KEYS.append(k)


_load_dotenv()


def get(name, default=None):
    return os.getenv(name, default)


OPENAI_API_KEY = os.getenv("OPENAI_API_KEY") or os.getenv("LLM_API_KEY") or ""
OPENAI_BASE_URL = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-6-luna")
OPENAI_REASONING = os.getenv("OPENAI_REASONING", "low")        # none|low|medium|high; empty = do not send
LLM_TIMEOUT_S = float(os.getenv("LLM_TIMEOUT_S", "30"))
LLM_ENABLED = os.getenv("LLM_ENABLED", "1") == "1"
# Prices in USD per 1M tokens (gpt-6-luna, OpenAI pricing page, Dec 2026). Change with the model.
PRICE_INPUT = float(os.getenv("PRICE_INPUT_PER_M", "0.10"))
PRICE_CACHED = float(os.getenv("PRICE_CACHED_PER_M", "0.01"))
PRICE_OUTPUT = float(os.getenv("PRICE_OUTPUT_PER_M", "0.50"))
USD_TO_RM = float(os.getenv("USD_TO_RM", "4.2"))