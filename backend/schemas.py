from typing import Any, Literal, Optional
from pydantic import BaseModel, Field


class ApiConfigRequest(BaseModel):
    provider: Literal["auto", "anthropic", "openai", "deepseek", "local"] = "auto"
    api_key: str = ""
    model: Optional[str] = None
    base_url: Optional[str] = None
    name: Optional[str] = None
    original_name: Optional[str] = None
    keep_key: bool = False
    use_env_key: bool = False


class ItemDefinitionRequest(BaseModel):
    extractedText: str
    filename: Optional[str] = None
    runId: Optional[str] = None


class AssetRequest(BaseModel):
    projectName: Optional[str] = None
    systemDescription: str
    optionalInfo: Optional[str] = None
    runId: Optional[str] = None
    fromDiagram: bool = False
    progressId: Optional[str] = None
    identifyOnly: bool = False


class AssetInventoryPreviewRequest(BaseModel):
    sourceText: str = Field(min_length=1, max_length=6000)


class ThreatRequest(BaseModel):
    projectName: Optional[str] = None
    systemDescription: Optional[str] = None
    assets: list[dict[str, Any]] = Field(default_factory=list)
    runId: Optional[str] = None


class AttackPathRequest(BaseModel):
    projectName: Optional[str] = None
    systemDescription: Optional[str] = None
    assets: list[dict[str, Any]] = Field(default_factory=list)
    threats: list[dict[str, Any]] = Field(default_factory=list)
    runId: Optional[str] = None


class RiskTreatmentRequest(BaseModel):
    projectName: Optional[str] = None
    systemDescription: Optional[str] = None
    assets: list[dict[str, Any]] = Field(default_factory=list)
    threats: list[dict[str, Any]] = Field(default_factory=list)
    attackPaths: list[dict[str, Any]] = Field(default_factory=list)
    runId: Optional[str] = None


class StructureDocxRequest(BaseModel):
    extractedText: str
    extractedHtml: Optional[str] = None
    filename: Optional[str] = None
    runId: Optional[str] = None


class DiagramRequest(BaseModel):
    projectName: Optional[str] = None
    description: str
    # Full ArchModel already on the canvas; presence switches the AI into "modify" mode.
    currentModel: Optional[dict[str, Any]] = None
    mode: Optional[Literal["create", "modify"]] = None
    runId: Optional[str] = None


class DiagramItemDefinitionRequest(BaseModel):
    projectName: Optional[str] = None
    diagram: dict[str, Any]
    runId: Optional[str] = None


class ExportExcelRequest(BaseModel):
    projectName: Optional[str] = None
    assets: list[dict[str, Any]] = Field(default_factory=list)
    threats: list[dict[str, Any]] = Field(default_factory=list)
    attackPaths: list[dict[str, Any]] = Field(default_factory=list)
    riskTreatments: list[dict[str, Any]] = Field(default_factory=list)
    itemAbbreviation: Optional[str] = "VIU"
