from pydantic import BaseModel, Field


class IngestRequest(BaseModel):
    text: str = Field(..., min_length=1)
    source: str = Field(..., min_length=1, description="e.g. 'bio', 'github', 'notion'")
    category: str = Field(..., min_length=1, description="e.g. 'about', 'projects', 'tech'")
    title: str | None = Field(None, description="Short heading shown with each chunk, e.g. 'HushKey password manager'")
    questions: list[str] = Field(default_factory=list, description="Example questions this text answers; helps search")
    replace: bool = Field(True, description="Delete earlier chunks of the same source first, so re-ingesting doesn't duplicate")


class IngestResponse(BaseModel):
    chunks_created: int
    source: str
    category: str
