import time
import uuid


def new_id(prefix: str = "") -> str:
    stamp = f"{int(time.time() * 1000):013x}"
    rand = uuid.uuid4().hex[:12]
    return f"{prefix}{stamp}-{rand}"