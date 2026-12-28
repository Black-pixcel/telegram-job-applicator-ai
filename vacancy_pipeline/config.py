"""Typed policy and compatibility settings. No file or environment loader."""

import re
from pathlib import Path
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .ai.profiles import Settings


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class ResumeConfig(Strict):
    path: str
    language: str | None = None


Percent = Annotated[int, Field(ge=0, le=100)]
Positive = Annotated[int, Field(ge=1)]
Language = Literal["ru", "en"]
ResumeSectionName = Literal["summary", "skills", "experience", "projects", "education", "languages"]
RESUME_SECTIONS = ("summary", "skills", "experience", "projects", "education", "languages")
PdfEngine = Literal["reportlab", "libreoffice"]
HexColor = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]
Margin = Annotated[int, Field(ge=12, le=35)]


class ProfileConfig(Strict):
    path: str = "./professional_profile.md"
    format: Literal["markdown"] = "markdown"
    cache_enabled: bool = True


class PreferenceGroup(Strict):
    # Preserve user-defined legacy preferences alongside validated policy fields.
    model_config = ConfigDict(extra="allow")


UnknownPolicy = Literal["allow", "review"]
ConstraintPolicy = Literal["allow", "review", "reject"]
Level = Literal["A1", "A2", "B1", "B2", "C1", "C2"]


class PayThreshold(Strict):
    amount: Annotated[float, Field(gt=0)]
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    period: Literal["month", "year", "hour"]
    tax: Literal["gross", "net"]


class SalaryPreferences(PreferenceGroup):
    minimum: PayThreshold | None = None
    desired: PayThreshold | None = None
    minimum_net_rub_monthly: Annotated[float, Field(ge=0)] | None = None
    desired_net_rub_monthly: Annotated[float, Field(ge=0)] | None = None
    unknown_salary_policy: UnknownPolicy = "allow"
    partial_salary_policy: UnknownPolicy = "review"

    @model_validator(mode="after")
    def unique_thresholds(self):
        if (self.minimum and self.minimum_net_rub_monthly is not None or
                self.desired and self.desired_net_rub_monthly is not None):
            raise ValueError("Задайте каждый порог оплаты только в одном формате")
        return self


class LocationPreferences(PreferenceGroup):
    allowed_countries: list[str] = ["*"]
    preferred_countries: list[str] = ["US", "RU"]
    excluded_countries: list[str] = []
    allow_relocation: bool = True
    allow_domestic_relocation: bool = True
    allow_remote: bool = True
    allow_hybrid: bool = True
    allow_office: bool = True
    unknown_location_policy: UnknownPolicy = "review"
    unknown_work_format_policy: UnknownPolicy = "allow"


class VisaPreferences(PreferenceGroup):
    prefer_sponsorship: bool = True
    unknown_sponsorship_policy: UnknownPolicy = "review"
    no_sponsorship_policy: UnknownPolicy = "review"
    countries_without_permit: list[str] = []
    allow_cross_border_remote: bool = True


class LanguagePreferences(PreferenceGroup):
    english_level: Level = "B1"
    other_languages: dict[str, Level] = {}
    higher_requirement_policy: ConstraintPolicy = "review"
    unknown_requirement_policy: UnknownPolicy = "allow"


class CompanyPreferences(PreferenceGroup):
    prefer_russian_speaking: bool = True


class Weights(Strict):
    duties: Annotated[float, Field(ge=0)] = 30
    mandatory: Annotated[float, Field(ge=0)] = 30
    experience: Annotated[float, Field(ge=0)] = 20
    level: Annotated[float, Field(ge=0)] = 10
    preferred: Annotated[float, Field(ge=0)] = 10


class Preferences(PreferenceGroup):
    salary: SalaryPreferences = Field(default_factory=SalaryPreferences)
    location: LocationPreferences = Field(default_factory=LocationPreferences)
    visa: VisaPreferences = Field(default_factory=VisaPreferences)
    language: LanguagePreferences = Field(default_factory=LanguagePreferences)
    company: CompanyPreferences = Field(default_factory=CompanyPreferences)
    weights: Weights = Field(default_factory=Weights)
    excluded_levels: list[str] = []


class DocumentLanguage(Strict):
    mode: Literal["auto", "ru", "en"] = "auto"
    default: Language = "ru"
    respect_employer_requirements: bool = True


class CoverLetterConfig(Strict):
    style: Literal["short_conversational", "neutral", "formal"] = "short_conversational"

    @model_validator(mode="before")
    @classmethod
    def legacy_style(cls, value):
        if isinstance(value, dict) and value.get("style") == "natural_professional":
            return value | {"style": "neutral"}
        return value

    min_words: Positive = 60
    max_words: Positive = 150
    telegram_max_words: Positive = 100
    telegram_target_min_words: Positive = 40
    telegram_target_max_words: Positive = 90
    email_target_max_words: Positive = 120
    russian_gender: Literal["neutral", "masculine", "feminine"] = "masculine"
    email_signature: bool = True
    safe_fallback: bool = True

    @model_validator(mode="after")
    def check_lengths(self):
        if (self.min_words > self.max_words or self.telegram_max_words > self.max_words
                or self.telegram_target_min_words > self.telegram_target_max_words):
            raise ValueError("Несовместимые ограничения длины письма")
        return self


class ResumeLayout(Strict):
    font_family: str = "Arial"
    font_size_pt: Annotated[float, Field(ge=10, le=14)] = 11
    min_font_size_pt: Annotated[float, Field(ge=10, le=14)] = 10.5
    heading_font_size_pt: Annotated[float, Field(ge=11, le=24)] = 13
    page_size: Literal["A4", "Letter"] = "A4"
    margin_mm: Margin = 17
    margin_top_mm: Margin | None = None
    margin_bottom_mm: Margin | None = None
    margin_left_mm: Margin | None = None
    margin_right_mm: Margin | None = None
    candidate_name_font_size_pt: Annotated[float, Field(ge=16, le=36)] = 23
    target_position_font_size_pt: Annotated[float, Field(ge=10, le=24)] = 13
    text_color: HexColor = "#222222"
    accent_color: HexColor = "#263B50"
    line_spacing: Annotated[float, Field(ge=1, le=2)] = 1.12
    section_spacing_pt: Annotated[float, Field(ge=0, le=24)] = 9
    paragraph_spacing_pt: Annotated[float, Field(ge=0, le=18)] = 4
    bullet_indent_mm: Annotated[int, Field(ge=3, le=16)] = 6
    section_order: list[ResumeSectionName] = Field(default_factory=lambda: list(RESUME_SECTIONS))

    @model_validator(mode="after")
    def check_order(self):
        if sorted(self.section_order) != sorted(RESUME_SECTIONS):
            raise ValueError("layout.section_order должен содержать каждый раздел ровно один раз")
        return self

    @property
    def margins(self):
        return tuple(getattr(self, f"margin_{side}_mm") or self.margin_mm
                     for side in ("top", "bottom", "left", "right"))


class ResumePhoto(Strict):
    enabled: bool = False
    path: str | None = None
    width_mm: Annotated[int, Field(ge=10, le=60)] = 30
    allowed_markets: list[str] = Field(default_factory=list)
    excluded_markets: list[str] = Field(default_factory=lambda: ["US", "GB"])
    position: Literal["top_right", "top_left"] = "top_right"


class IndividualResumeConfig(Strict):
    repair_attempts: Annotated[int, Field(ge=0, le=10)] | None = None
    mode: Literal["disabled", "all_suitable", "high_match", "on_demand", "hybrid"] = "all_suitable"
    high_match_min_score: Percent = 80
    fallback_to_existing: bool = True
    existing_context: Literal["full", "compact", "auto"] = "auto"
    compact_max_chars: Annotated[int, Field(ge=300, le=30000)] = 2800
    output_formats: list[Literal["docx", "pdf"]] = Field(default_factory=lambda: ["docx", "pdf"])
    target_pages: Positive = 2
    max_pages: Positive = 3
    summary_max_words: Positive = 120
    max_skills: Positive = 25
    max_projects: Annotated[int, Field(ge=0)] = 3
    max_responsibilities_per_employer: Positive = 5
    max_achievements_per_employer: Positive = 5
    min_recent_experience_bullets: Positive = 4
    min_earlier_experience_bullets: Positive = 2
    include_education: bool = True
    include_languages: bool = True
    templates: dict[Language, str] = Field(default_factory=dict)
    layout: ResumeLayout = Field(default_factory=ResumeLayout)
    photo: ResumePhoto = Field(default_factory=ResumePhoto)

    @model_validator(mode="after")
    def check_layout(self):
        if (self.target_pages > self.max_pages or self.layout.min_font_size_pt > self.layout.font_size_pt
                or not self.output_formats or len(set(self.output_formats)) != len(self.output_formats)):
            raise ValueError("Несовместимые размеры, страницы или форматы резюме")
        return self


class PdfFonts(Strict):
    regular: str | None = None
    bold: str | None = None
    italic: str | None = None
    bold_italic: str | None = None
    fallback_families: list[str] = Field(default_factory=lambda: ["Noto Sans", "Liberation Sans", "DejaVu Sans"])

    @property
    def faces(self):
        return self.regular, self.bold, self.italic, self.bold_italic


class ReportLabRendering(Strict):
    compression: bool = True
    keep_headings_with_content: bool = True
    avoid_orphan_lines: bool = True
    fonts: PdfFonts = Field(default_factory=PdfFonts)


class DocumentRendering(Strict):
    docx_engine: Literal["docxtpl"] = "docxtpl"
    docx_style_source: Literal["template", "config"] = "template"
    pdf_engine: Literal["reportlab", "libreoffice", "auto", "disabled"] = "reportlab"
    pdf_fallback_engine: PdfEngine | None = None
    libreoffice_path: str | None = None
    timeout_seconds: Positive = 60
    parallel_conversions: Annotated[int, Field(ge=1, le=8)] = 2
    retries: Annotated[int, Field(ge=0, le=4)] = 1
    reportlab: ReportLabRendering = Field(default_factory=ReportLabRendering)

    @model_validator(mode="after")
    def check_engines(self):
        if self.pdf_fallback_engine and self.pdf_engine in (self.pdf_fallback_engine, "disabled"):
            raise ValueError("Несовместимые pdf_engine и pdf_fallback_engine")
        return self


class DocumentStorage(Strict):
    directory: str = "generated_resumes"
    reuse_identical_vacancies: bool = True
    filename_pattern: str = "{candidate}_{position}"

    @model_validator(mode="after")
    def check_pattern(self):
        from string import Formatter

        if self.filename_pattern == "{candidate}_{position}_{company}":
            self.filename_pattern = "{candidate}_{position}"
        for _, field, spec, conversion in Formatter().parse(self.filename_pattern):
            if field is not None and (field not in {"candidate", "position"} or spec or conversion):
                raise ValueError("Допустимые поля filename_pattern: candidate, position")
        return self


class HistoricalReprocessing(Strict):
    historical_policy: Literal["current_scope_only", "recent"] = "current_scope_only"
    max_vacancy_age_days: Positive = 14
    max_historical_items_per_run: Positive = 100
    max_backlog_items_per_run: Positive = 250
    max_backlog_age_days: Positive = 30


class ApplicationDocumentsConfig(Strict):
    enabled: bool = True
    mode: Literal["automatic", "on_demand", "disabled"] = "automatic"
    min_match_score: Percent | None = 60
    eligible_decisions: list[Literal["suitable", "needs_review"]] = Field(
        default_factory=lambda: ["suitable", "needs_review"]
    )
    language: DocumentLanguage = Field(default_factory=DocumentLanguage)
    cover_letter: CoverLetterConfig = Field(default_factory=CoverLetterConfig)
    resume: IndividualResumeConfig = Field(default_factory=IndividualResumeConfig)
    rendering: DocumentRendering = Field(default_factory=DocumentRendering)
    storage: DocumentStorage = Field(default_factory=DocumentStorage)
    reprocessing: HistoricalReprocessing = Field(default_factory=HistoricalReprocessing)

    @model_validator(mode="after")
    def check_output(self):
        if self.rendering.pdf_engine == "disabled" and self.resume.output_formats == ["pdf"]:
            raise ValueError("Вывод только PDF требует включённого PDF-движка")
        return self


class CodexConfig(Strict):
    model: Annotated[str, Field(min_length=1, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:/-]*$")] = "gpt-6-luna"
    stage1_reasoning_effort: Literal["low", "medium", "high", "xhigh", "max"] = "low"
    stage2_reasoning_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    complex_analysis_model: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:/-]*$")] | None = None
    retry_analysis_model: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:/-]*$")] | None = None
    document_model: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:/-]*$")] | None = None
    retry_document_model: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:/-]*$")] | None = None
    complex_analysis_reasoning: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    retry_analysis_reasoning: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    retry_document_reasoning: Literal["low", "medium", "high", "xhigh", "max"] | None = None

    def operation(self, stage, *, retry=False, complex_analysis=False):
        model = self.model if stage == 1 else self.document_model or self.model
        reasoning = self.stage1_reasoning_effort if stage == 1 else self.stage2_reasoning_effort
        if stage == 1 and complex_analysis:
            model = self.complex_analysis_model or model
            reasoning = self.complex_analysis_reasoning or reasoning
        if retry:
            model = (self.retry_analysis_model if stage == 1 else self.retry_document_model) or model
            reasoning = (self.retry_analysis_reasoning if stage == 1 else self.retry_document_reasoning) or reasoning
        return model, reasoning
    stage1_batch_size: Annotated[int, Field(ge=1, le=20)] = 20
    stage1_complex_batch_size: Annotated[int, Field(ge=1, le=20)] = 10
    stage1_complex_text_bytes: Positive = 4000
    stage2_batch_size: Annotated[int, Field(ge=1, le=20)] = 5
    stage2_letter_only_batch_size: Annotated[int, Field(ge=1, le=20)] = 10
    parallel_requests: Annotated[int, Field(ge=1, le=5)] = 5
    retries: Annotated[int, Field(ge=0, le=10)] = 2
    phase_timeouts: dict[Literal["1A", "1B", "2"], Annotated[int, Field(ge=1, le=3600)]] = Field(default_factory=dict)
    complex_timeout_extra_seconds: Annotated[int, Field(ge=0, le=1800)] = 0
    adaptive_parallelism: bool = True
    circuit_failure_limit: Annotated[int, Field(ge=1, le=100)] = 8
    retry_item_budget: Annotated[int, Field(ge=0)] = 600
    timeout_seconds: Annotated[int, Field(ge=1, le=3600)] = 300
    target_input_tokens: Positive = 24000
    max_input_tokens: Positive = 32000
    max_context_tokens: Annotated[int, Field(ge=1000)] = 120_000
    max_output_tokens: Annotated[int, Field(ge=100)] = 32_000
    retry_backoff_seconds: Annotated[float, Field(ge=0, le=60)] = 1.0
    progress_interval_seconds: Annotated[float, Field(ge=1, le=300)] = 20.0
    max_input_bytes: Annotated[int, Field(ge=100, le=2_000_000)] = 150_000
    max_output_bytes: Annotated[int, Field(ge=100, le=2_000_000)] = 100_000
    stage1_output_bytes_per_item: Annotated[int, Field(ge=1)] = 2400
    stage2_output_bytes_per_item: Annotated[int, Field(ge=1)] = 10000
    stage2_letter_only_output_bytes_per_item: Positive = 1400


class ExternalFetchConfig(Strict):
    enabled: Literal[False] = False
    mode: Literal["ai_on_demand"] = "ai_on_demand"
    parallel_requests: Annotated[int, Field(ge=1, le=32)] = 5
    per_domain: Annotated[int, Field(ge=1, le=16)] = 2
    timeout_seconds: Annotated[int, Field(ge=1, le=120)] = 90
    retries: Annotated[int, Field(ge=0, le=4)] = 1
    max_links_per_post: Annotated[int, Field(ge=1, le=20)] = 5
    max_digest_links_per_post: Annotated[int, Field(ge=1, le=20)] = 12
    max_text_chars_per_page: Annotated[int, Field(ge=500, le=100_000)] = 20_000
    max_response_bytes: Annotated[int, Field(ge=1024, le=20_000_000)] = 5_000_000
    max_document_bytes: Annotated[int, Field(ge=1024, le=30_000_000)] = 10_000_000
    max_redirects: Annotated[int, Field(ge=0, le=10)] = 5
    cache_ttl_hours: Annotated[int, Field(ge=1, le=720)] = 24
    failed_cache_ttl_hours: Annotated[int, Field(ge=1, le=720)] = 6
    refresh_max_age_days: Annotated[int, Field(ge=0, le=365)] = 14
    max_refresh_resources_per_run: Annotated[int, Field(ge=0, le=5000)] = 100
    max_fetch_resources_per_run: Annotated[int, Field(ge=1, le=5000)] = 1200
    max_http_requests_per_run: Annotated[int, Field(ge=1, le=10000)] = 3000
    use_stale_on_error: bool = True
    network_profile: Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]{1,64}$")] = "default"
    verify_ssl: Literal[True] = True
    http2: bool = True
    trust_env: bool = False
    ca_bundle: str | None = None
    proxy_env: str | None = None
    domain_proxy_env: dict[str, str] = Field(default_factory=dict)
    connect_timeout_seconds: Positive = 10
    read_timeout_seconds: Positive = 30
    write_timeout_seconds: Positive = 10
    pool_timeout_seconds: Positive = 10
    keepalive_expiry_seconds: Positive = 30
    curl_fallback: bool = True
    curl_timeout_seconds: Positive = 30
    playwright_fallback: bool = False
    browser_timeout_seconds: Positive = 45
    browser_pages: Annotated[int, Field(ge=1, le=5)] = 2
    hh_api: bool = False
    telethon: bool = True
    deferred_seconds: Annotated[list[Positive], Field(min_length=1, max_length=10)] = [300, 1800, 7200]
    task_ttl_hours: Positive = 48
    circuit_threshold: Annotated[int, Field(ge=2)] = 4
    cooldown_seconds: Positive = 300
    min_samples: Annotated[int, Field(ge=2)] = 10
    adaptive: bool = True
    domain_attempt_seconds: dict[str, Positive] = Field(default_factory=lambda: {"trudvsem.ru": 5})
    dns_timeout_seconds: Positive = 5
    attempt_timeout_seconds: Positive = 18
    api_timeout_seconds: Positive = 5
    fallback_reserve_seconds: Positive = 12
    content_wait_seconds: Positive = 4
    probe_interval_seconds: Positive = 900
    retry_jitter: Annotated[float, Field(ge=0, le=1)] = 0.15
    browser_block_analytics: bool = True
    browser_cache_bytes: Annotated[int, Field(ge=0, le=100_000_000)] = 12000000
    browser_cache_seconds: Positive = 120
    browser_max_requests: Annotated[int, Field(ge=1, le=100)] = 24
    diagnostic_artifacts: bool = False
    artifact_max_bytes: Positive = 500000
    artifact_total_bytes: Positive = 10000000
    artifact_days: Positive = 7
    statistics_hours: Positive = 48
    domain_priority: dict[str, Literal["httpx","curl","playwright"]] = Field(default_factory=dict)
    target_resource_tokens: Positive = 4000
    max_resource_tokens: Positive = 8000
    target_vacancy_tokens: Positive = 8000
    max_vacancy_tokens: Positive = 12000

    @model_validator(mode="after")
    def validate_network(self):
        if (self.target_resource_tokens > self.max_resource_tokens or
                self.target_vacancy_tokens > self.max_vacancy_tokens or self.max_resource_tokens > self.max_vacancy_tokens):
            raise ValueError("Некорректные ограничения контекста")
        if any(not re.fullmatch(r"[A-Z_][A-Z_0-9]*", key)
               for key in [*self.domain_proxy_env.values(), *([self.proxy_env] if self.proxy_env else [])]):
            raise ValueError("Для прокси задайте имя переменной окружения")
        return self
    max_enrichment_rounds: Literal[1] = 1
    enriched_batch_size: Annotated[int, Field(ge=1, le=20)] = 6
    enriched_light_batch_size: Annotated[int, Field(ge=1, le=20)] = 10
    enriched_max_input_bytes: Annotated[int, Field(ge=100, le=2_000_000)] = 65_000


class Prompts(Strict):
    stage1: str = "./prompts/stage1.md"
    stage2: str = "./prompts/stage2.md"


PositiveDays = Annotated[int, Field(ge=1, le=36500)]
Ratio = Annotated[float, Field(ge=0, le=1)]


class SourceRatingWeights(Strict):
    exclusive_relevant_per_day: Ratio = 0.30
    relevant_per_day: Ratio = 0.20
    relevant_per_100_posts: Ratio = 0.20
    exclusive_relevant_per_100_posts: Ratio = 0.15
    international_relevant: Ratio = 0.05
    relocation_relevant: Ratio = 0.05
    publication_speed: Ratio = 0.05


class SourceStatisticsConfig(Strict):
    enabled: bool = True
    default_period_days: PositiveDays = 14
    available_periods_days: list[PositiveDays] = Field(default_factory=lambda: [7, 14, 30, 90])
    min_posts_for_recommendation: Annotated[int, Field(ge=1)] = 50
    min_observation_days: PositiveDays = 14
    high_match_threshold: Annotated[int, Field(ge=0, le=100)] = 80
    match_bucket_starts: list[Annotated[int, Field(ge=0, le=100)]] = Field(
        default_factory=lambda: [0, 40, 60, 70, 80, 90]
    )
    export_csv: bool = True
    export_json: bool = True
    include_in_html_report: bool = True
    overlap_enabled: bool = True
    high_overlap_threshold: Ratio = 0.85
    exclusion_simulation_enabled: bool = True
    coverage_targets: list[Annotated[float, Field(gt=0, le=1)]] = Field(
        default_factory=lambda: [0.90, 0.95, 0.99, 1.00]
    )
    recommendations_enabled: bool = True
    rating_weights: SourceRatingWeights = Field(default_factory=SourceRatingWeights)

    @model_validator(mode="after")
    def validate_statistics(self):
        starts = self.match_bucket_starts
        if not starts or starts[0] != 0 or starts != sorted(set(starts)):
            raise ValueError("Границы match_bucket_starts должны возрастать от 0")
        if self.default_period_days not in self.available_periods_days:
            raise ValueError("default_period_days должен входить в available_periods_days")
        if not any(self.rating_weights.model_dump().values()):
            raise ValueError("Хотя бы один вес рейтинга должен быть положительным")
        return self


class WebServerConfig(Strict):
    enabled: bool = True
    host: Literal["127.0.0.1", "::1"] = "127.0.0.1"
    port: Annotated[int, Field(ge=1024, le=65535)] = 8765
    start_after_run: bool = True
    open_browser: bool = True
    reuse_running_server: bool = True
    generation_workers: Annotated[int, Field(ge=1, le=5)] = 2
    job_poll_interval_ms: Annotated[int, Field(ge=250, le=30000)] = 1500
    sqlite_busy_timeout_ms: Annotated[int, Field(ge=1000, le=60000)] = 10000
    readiness_timeout_seconds: Annotated[int, Field(ge=2, le=120)] = 20
    default_view: Literal["new", "all"] = "new"
    page_size: Annotated[int, Field(ge=10, le=1000)] = 200
    recover_queue: bool = True


class LogsConfig(Strict):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    server_file: str = "logs/server.log"
    max_bytes: Annotated[int, Field(ge=1024)] = 5_000_000
    backups: Annotated[int, Field(ge=1, le=30)] = 4


class ManualPolicy(Strict):
    auto_evaluate: list[str] = Field(default_factory=lambda: ["Не проверено", "Откликнуться"])
    auto_documents: list[str] = Field(default_factory=lambda: ["Не проверено", "Откликнуться"])


class OutboundConfig(Strict):
    enabled: bool = True
    applications_enabled: bool = True
    daily_application_limit: Positive = 10
    require_application_preview: bool = True
    dry_run: bool = False
    prefer_pdf_resume: bool = True
    network_timeout_seconds: Annotated[int, Field(ge=1, le=120)] = 30


class TelegramActionsConfig(OutboundConfig):
    unsubscribe_enabled: bool = True
    application_delay_min_seconds: Positive = 60
    application_delay_max_seconds: Positive = 120
    unsubscribe_delay_min_seconds: Positive = 15
    unsubscribe_delay_max_seconds: Positive = 30
    daily_unsubscribe_limit: Positive = 20
    operation_timeout_seconds: Annotated[int, Field(ge=1, le=600)] = 180
    send_letter_as_caption: bool = True
    exclude_unsubscribed_sources: bool = True

    @model_validator(mode="after")
    def check_delays(self):
        if (self.application_delay_min_seconds > self.application_delay_max_seconds
                or self.unsubscribe_delay_min_seconds > self.unsubscribe_delay_max_seconds):
            raise ValueError("Минимальный интервал превышает максимальный")
        return self


class GmailActionsConfig(OutboundConfig):
    application_delay_seconds: Positive = 60


class TelegramSourcesConfig(Strict):
    channel: bool = True
    supergroup: bool = True
    group: bool = True
    bot: bool = True
    private_chat: bool = True
    include_outgoing: bool = False
    include_forwarded: bool = True
    inline_urls: bool = True


class Config(Strict):
    telegram_sources: TelegramSourcesConfig = Field(default_factory=TelegramSourcesConfig)

    @field_validator("channels", mode="before")
    @classmethod
    def numeric_peers(cls, values):
        if isinstance(values, list):
            return [str(value) if type(value) is int else value for value in values]
        return values

    telegram_actions: TelegramActionsConfig = Field(default_factory=TelegramActionsConfig)
    gmail_actions: GmailActionsConfig = Field(default_factory=GmailActionsConfig)
    channels: list[str] = Field(default_factory=list)
    channel_folders: list[str] = Field(default_factory=list)
    resumes: list[ResumeConfig] = Field(default_factory=list)
    professional_profile: ProfileConfig = Field(default_factory=ProfileConfig)
    application_documents: ApplicationDocumentsConfig = Field(default_factory=ApplicationDocumentsConfig)
    first_scan_days: Annotated[int, Field(ge=1, le=36500)] = 14
    edit_scan_days: Annotated[int, Field(ge=0, le=365)] = 3
    tg_connection_mode: Literal["abridged", "full", "obfuscated"] = "abridged"
    timezone: str = "Europe/Moscow"
    data_dir: str = "./data"
    archives_dir: str | None = None
    session_path: str | None = None
    telegram_api_env_file: str | None = None
    open_html_report: bool = True
    web_server: WebServerConfig = Field(default_factory=WebServerConfig)
    logs: LogsConfig = Field(default_factory=LogsConfig)
    manual_policy: ManualPolicy = Field(default_factory=ManualPolicy)
    # Source IDs in this list make publication date and channel part of the analysis identity.
    source_sensitive_channels: list[str] = Field(default_factory=list)
    job_preferences: dict = Field(default_factory=dict)
    min_fit_score: Annotated[int, Field(ge=0, le=100)] = 70
    manual_review_min_score: Annotated[int, Field(ge=0, le=100)] = 60
    ai: Settings = Field(default_factory=Settings)
    ai_backend: Literal["fake"] = "fake"
    codex: CodexConfig = Field(default_factory=CodexConfig)
    external_fetch: ExternalFetchConfig = Field(default_factory=ExternalFetchConfig)
    source_statistics: SourceStatisticsConfig = Field(default_factory=SourceStatisticsConfig)
    prompts: Prompts = Field(default_factory=Prompts)

    @model_validator(mode="after")
    def check_settings(self):
        ZoneInfo(self.timezone)
        self.ai.validate_routes(self.codex)
        if self.manual_review_min_score > self.min_fit_score:
            raise ValueError("Порог ручной проверки выше min_fit_score")
        if any(not value.strip() for value in self.channels + self.channel_folders):
            raise ValueError("Пустое имя канала или папки")
        names = [Path(resume.path).name for resume in self.resumes]
        if len(set(names)) != len(names):
            raise ValueError("Имена файлов резюме должны быть уникальны")
        def check_preferences(value):
            if isinstance(value, dict):
                for key, item in value.items():
                    if any(part in key.casefold() for part in (
                        "password", "secret", "token", "api_key", "api_hash", "session", "cookie"
                    )):
                        raise ValueError("Храните секреты в .env или окружении")
                    check_preferences(item)
            elif isinstance(value, list):
                for item in value:
                    check_preferences(item)

        check_preferences(self.job_preferences)
        self.job_preferences = Preferences.model_validate(self.job_preferences).model_dump()
        if not sum(self.job_preferences["weights"].values()):
            raise ValueError("Нужен хотя бы один положительный вес оценки")
        return self


def select_ai(cfg, name=None):
    if name is not None:
        cfg.ai.default_profile = name
    cfg.ai.selected()
    cfg.ai.validate_routes(cfg.codex)
    return cfg
