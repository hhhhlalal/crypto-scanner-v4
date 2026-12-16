import os
import json
from typing import Dict, List
import struct
from typing import Optional

from utils.paths import feature_store_dir

class FeatureStore:
    """
    Incremental Feature Store using local append-only files (or memmap) 
    to store feature arrays in realtime, preventing re-calculation.
    """
    def __init__(self, directory: Optional[str] = None):
        self.directory = directory or feature_store_dir()
        os.makedirs(self.directory, exist_ok=True)
        self.index_file = os.path.join(self.directory, "feature_index.json")
        self.data_file = os.path.join(self.directory, "features.bin")
        self._load_index()

    def _load_index(self):
        if os.path.exists(self.index_file):
            with open(self.index_file, "r") as f:
                self.index = json.load(f)
        else:
            self.index = {"count": 0, "features": []}

    def _save_index(self):
        with open(self.index_file, "w") as f:
            json.dump(self.index, f)

    def append_feature(self, timestamp_ms: int, symbol: str, features: Dict[str, float]):
        """
        Append a new feature vector to the store.
        """
        # Ensure consistent ordering
        if not self.index["features"]:
            self.index["features"] = list(features.keys())
            self._save_index()
            
        feature_order = self.index["features"]
        vector = [features.get(k, 0.0) for k in feature_order]
        
        # Serialize to binary (timestamp + vector)
        with open(self.data_file, "ab") as f:
            f.write(struct.pack("q", timestamp_ms))
            f.write(struct.pack(f"{len(vector)}f", *vector))
            
        self.index["count"] += 1
        self._save_index()

    def get_features(self, start_ms: int, end_ms: int) -> List[Dict[str, float]]:
        """
        Retrieve features within a time window.
        """
        if not os.path.exists(self.data_file) or self.index["count"] == 0:
            return []
            
        results = []
        feature_order = self.index["features"]
        record_size = 8 + (len(feature_order) * 4) # 8 bytes for timestamp, 4 bytes per float
        
        with open(self.data_file, "rb") as f:
            while True:
                data = f.read(record_size)
                if not data:
                    break
                
                timestamp = struct.unpack("q", data[:8])[0]
                if start_ms <= timestamp <= end_ms:
                    vector = struct.unpack(f"{len(feature_order)}f", data[8:])
                    feat_dict = dict(zip(feature_order, vector))
                    feat_dict["timestamp_ms"] = timestamp
                    results.append(feat_dict)
                    
        return results
