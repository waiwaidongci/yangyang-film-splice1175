"""Generate the deterministic synthetic observation batch."""
import numpy as np


def observation(i, rng):
    seam = rng.uniform(28, 225)
    curl = rng.uniform(0.1, 13.6)
    adhesive = rng.uniform(15, 88)
    slow = seam > 156 or (curl > 7.9 and adhesive > 41)
    return {"seam_um": seam, "curl_mm": curl, "adhesive_score": adhesive, "slow_lane": int(slow)}


def sample_rows():
    rng = np.random.default_rng(560)
    rows = []
    for i in range(180):
        measurements = observation(i, rng)
        values = {key: value.item() if isinstance(value, np.generic) else value for key, value in measurements.items()}
        rows.append({"id": f"film-sp-{i + 1:03d}", **values})
    return rows
