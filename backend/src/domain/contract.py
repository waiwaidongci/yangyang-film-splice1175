"""Input contract for 胶片接缝数字化分流."""
from pydantic import BaseModel, ConfigDict, Field


SLUG = 'yangyang-film-splice'
TITLE = '胶片接缝数字化分流'
METHOD = '剪枝分类树'
TEAM = '雾桥电影资料馆扫描组'
WORKFLOW = '用接缝厚度偏差、翘曲与粘性判断微缩片需不需要走慢速修复通道。'
DOWNSTREAM = '向扫描值班交接可读规则以及留出片段路由。'
RESOURCE = 'film-splices'
SAMPLE_FILE = 'reel-F38-splices.csv'
MIN_ROWS = 35


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    seam_um: float = Field(ge=0, le=300)
    curl_mm: float = Field(ge=0, le=35)
    adhesive_score: float = Field(ge=0, le=100)
    slow_lane: int = Field(ge=0, le=1)


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    max_depth: int = Field(3, ge=1, le=7)


def normalize(rows):
    identifiers = {row["id"] for row in rows}
    if len(identifiers) != len(rows):
        raise ValueError("Observation IDs must be unique within a batch.")
    return rows
