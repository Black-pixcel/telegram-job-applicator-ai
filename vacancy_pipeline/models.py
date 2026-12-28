"""Model response contracts. Validation covers representation and references."""

from typing import Annotated, Literal

from pydantic import Field, create_model, model_validator

from .config import Strict

Text = Annotated[str, Field(min_length=1)]
Score = Annotated[int, Field(ge=0, le=100)]
Amount = Annotated[float, Field(ge=0)]


class Salary(Strict):
    min: Amount | None
    max: Amount | None
    currency: str | None
    period: str | None
    tax: Literal["gross", "net", "unknown"]
    text: Text


class Contact(Strict):
    type: Literal["telegram", "email", "url", "phone", "other"]
    value: Text


class Requirement(Strict):
    component: Literal["duties", "mandatory", "experience", "level", "preferred"]
    requirement: Text
    mandatory: bool
    evidence: list[Text]
    fit: Literal["confirmed", "partial", "transferable", "mismatch", "unknown", "unspecified", "ambiguous"]
    reason: Text


class HiringConditions(Strict):
    evidence: list[Text] = Field(default_factory=list)
    required_english: Literal["A1", "A2", "B1", "B2", "C1", "C2"] | None = None
    english_mandatory: bool | None = None
    local_permit_required: bool | None = None
    cross_border_remote: bool | None = None
    relocation_required: Literal["international", "domestic"] | None = None
    russian_speaking: bool | None = None
    level: str | None = None


class Vacancy(Strict):
    evaluation: list[Requirement] = Field(default_factory=list)
    conditions: HiringConditions | None = None
    title: Text
    company: str | None = None
    location: str | None = None
    work_format: Literal["remote", "hybrid", "office", "unknown"] = "unknown"
    salary: Salary | None = None
    requirements: list[Text] = Field(default_factory=list)
    contacts: list[Contact] = Field(default_factory=list)
    vacancy_text: Text
    opening_url: str | None = None
    match_percent: Score | None = None
    confidence: Literal["high", "medium", "low"] = "low"
    decision: Literal["suitable", "needs_review", "rejected"]
    reason: Text
    repair_slot: Annotated[int, Field(ge=0)] | None = None
    external_link_ids: list[Text] = Field(default_factory=list)
    identity_link_id: str | None = None
    external_review: bool = False
    target_role: str | None = None
    role_family: Literal["professional", "adjacent", "out_of_scope", "unclear"] | None = None
    critical_blocker: bool = False
    sufficient_information: bool = True
    document_language: Literal["ru", "en"] | None = None
    document_language_evidence: str | None = None
    market: Annotated[str, Field(pattern=r"^[A-Z]{2}$")] | None = None

    vacancy_status: Literal["active", "closed", "archived", "unknown"] = "unknown"
    vacancy_status_evidence: str | None = None
    seniority_status: Literal["meets", "blocked", "clarify", "unknown"] = "unknown"
    location_status: Literal["meets", "blocked", "clarify", "unknown"] = "unknown"
    language_status: Literal["meets", "blocked", "clarify", "unknown"] = "unknown"
    relocation_status: Literal["meets", "blocked", "clarify", "unknown"] = "unknown"
    visa_sponsorship: Literal["offered", "not_offered", "unknown"] = "unknown"
    information_completeness: Literal["complete", "partial", "insufficient"] = "partial"
    mandatory_requirements: list[Text] = Field(default_factory=list)
    preferred_requirements: list[Text] = Field(default_factory=list)
    missing_skills: list[Text] = Field(default_factory=list)
    confirmed_requirements: list[Text] = Field(default_factory=list)
    unverified_requirements: list[Text] = Field(default_factory=list)
    critical_blockers: list[Text] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_shape(self):
        if not self.title.strip() or not self.vacancy_text.strip() or not self.reason.strip():
            raise ValueError("title, vacancy_text и reason должны содержать текст")
        if self.salary and self.salary.min is not None and self.salary.max is not None and self.salary.min > self.salary.max:
            raise ValueError("Нижняя граница зарплаты выше верхней")
        if self.vacancy_status in {"closed", "archived", "active"} and not (self.vacancy_status_evidence or "").strip():
            raise ValueError("Для подтверждённой актуальности требуется основание из источника")
        return self


class ExternalRequest(Strict):
    link_id: Text
    reason: Text


class PostResult(Strict):
    post_id: Text
    kind: Literal["vacancies", "non_vacancy", "unavailable"]
    vacancies: list[Vacancy] = Field(default_factory=list)
    reason: str | None = None
    processing_status: Literal["final", "needs_external_data"] = "final"
    external_requests: list[ExternalRequest] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_kind(self):
        if self.processing_status == "needs_external_data":
            if not self.external_requests or self.kind == "non_vacancy":
                raise ValueError("Промежуточный ответ требует external_requests и извлечённых вакансий либо unavailable")
        elif self.external_requests:
            raise ValueError("Окончательный ответ требует пустого external_requests")
        if bool(self.vacancies) != (self.kind == "vacancies"):
            raise ValueError("kind и наличие vacancies должны согласовываться")
        return self


class LetterResult(Strict):
    vacancy_id: Text
    status: Literal["ready", "not_ready"]
    letter: str | None
    reason: str | None

    @model_validator(mode="after")
    def check_status(self):
        if self.status == "ready":
            if not self.letter or not self.letter.strip() or self.reason is not None:
                raise ValueError("Для ready необходимо письмо и reason=null")
        elif self.letter is not None or not self.reason or not self.reason.strip():
            raise ValueError("Для not_ready необходима причина и letter=null")
        return self


class FactText(Strict):
    text: Annotated[str, Field(min_length=1, max_length=4000)]
    source_fact_ids: list[Text]


class EmploymentSelection(Strict):
    employment_id: Text
    responsibilities: list[FactText]
    achievements: list[FactText]


class ProjectSelection(Strict):
    project_id: Text
    description: FactText


class ResumeAdaptation(Strict):
    target_position: Annotated[str, Field(min_length=1, max_length=160)]
    professional_summary: FactText
    skills: list[FactText]
    employment: list[EmploymentSelection]
    projects: list[ProjectSelection]


class DocumentBundle(Strict):
    vacancy_id: Text
    cover_letter: FactText | None
    resume: ResumeAdaptation | None
    selected_resume_id: str | None
    needs_full_resume_context: bool
    letter_reason: str | None
    resume_reason: str | None


class BundleEnvelope(Strict):
    """Validate components independently so a malformed resume cannot discard a letter."""

    vacancy_id: Text
    fixes: object = None
    cover_letter: object = None
    resume: object = None
    selected_resume_id: object = None
    needs_full_resume_context: object = False
    letter_reason: object = None
    resume_reason: object = None


RESULT_MODELS = {1: PostResult, 2: BundleEnvelope}
SCHEMAS = {
    stage: create_model(f"Stage{stage}", __base__=Strict, results=(list[model], ...)).model_json_schema()
    for stage, model in {1: PostResult, 2: DocumentBundle}.items()
}


# Historical inputs and test providers may omit new fields. Codex always receives
# a strict response schema where every declared object field is required.
def _require_fields(node):
    if isinstance(node, dict):
        node.pop("default", None)
        if isinstance(node.get("title"), str):
            node.pop("title")
        if "properties" in node:
            node["required"] = list(node["properties"])
        for item in node.values():
            _require_fields(item)
    elif isinstance(node, list):
        for item in node:
            _require_fields(item)


for schema in SCHEMAS.values():
    _require_fields(schema)


DOCUMENT_MODES = {
    ("resume",): "individual_resume",
    ("letter", "resume"): "individual_with_letter",
    ("letter",): "letter_only",
    ("selection",): "existing_resume_selection",
    ("letter", "selection"): "existing_with_letter",
}

_DOCUMENT_REQUESTS = {frozenset(names): (names, mode) for names, mode in DOCUMENT_MODES.items()}


def document_mode(components):
    """Use the schema order for payloads, instructions and task hashes."""
    names = tuple(components)
    if all(isinstance(name, str) for name in names):
        unique = frozenset(names)
        if len(unique) == len(names) and unique in _DOCUMENT_REQUESTS:
            return _DOCUMENT_REQUESTS[unique]
    raise ValueError(f"Неподдерживаемая комбинация компонентов Stage 2: {names!r}")


DOCUMENT_FIELDS = {
    "letter": {"cover_letter": (FactText | None, ...), "letter_reason": (str | None, ...)},
    "resume": {"resume": (ResumeAdaptation | None, ...), "resume_reason": (str | None, ...)},
    "selection": {"selected_resume_id": (str | None, ...), "needs_full_resume_context": (bool, ...),
                  "resume_reason": (str | None, ...)},
}
DOCUMENT_SCHEMAS = {}
for components, mode in DOCUMENT_MODES.items():
    fields = {"vacancy_id": (Text, ...)}
    for component_name in components:
        fields.update(DOCUMENT_FIELDS[component_name])
    result = create_model(mode, __base__=Strict, **fields)
    schema = create_model(mode + "_response", __base__=Strict, results=(list[result], ...)).model_json_schema()
    _require_fields(schema)
    DOCUMENT_SCHEMAS[mode] = schema


class ClaimFix(Strict):
    slot: Text
    replacement: FactText | None


class ClaimResponse(Strict):
    vacancy_id: Text
    fixes: list[ClaimFix]


CLAIM_SCHEMA = create_model("ClaimResponseList", __base__=Strict, results=(list[ClaimResponse], ...)).model_json_schema()
_require_fields(CLAIM_SCHEMA)
