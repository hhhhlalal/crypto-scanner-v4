import time
import math
from datetime import datetime
import pytz

def get_session_features(timestamp_ms: int = None) -> dict:
    if timestamp_ms is None:
        timestamp_ms = int(time.time() * 1000)
    
    dt = datetime.fromtimestamp(timestamp_ms / 1000, tz=pytz.UTC)
    hour = dt.hour
    minute = dt.minute
    time_float = hour + minute / 60.0
    
    # 0=Asia (0:00 - 8:00 UTC)
    # 1=EU (8:00 - 14:00 UTC)
    # 2=US (14:00 - 22:00 UTC)
    # 3=Off (22:00 - 24:00 UTC)
    if 0 <= time_float < 8:
        session_id = 0
    elif 8 <= time_float < 14:
        session_id = 1
    elif 14 <= time_float < 22:
        session_id = 2
    else:
        session_id = 3
        
    session_hour_sin = math.sin(2 * math.pi * time_float / 24.0)
    session_hour_cos = math.cos(2 * math.pi * time_float / 24.0)
    
    return {
        "session_id": float(session_id),
        "session_hour_sin": float(session_hour_sin),
        "session_hour_cos": float(session_hour_cos)
    }
