from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    # GitHub
    github_webhook_secret: str
    github_token: str

    # AI model endpoint (OpenAI-compatible)
    openai_base_url: str
    openai_api_key: str
    model_name: str = "gpt-4o"
    agent_max_turns: int = 10

    # Skills — "all" or comma-separated function names
    enabled_skills: str = "all"

    # Master switch — set false to skip LLM entirely and return deterministic findings only.
    # Useful for LLM provider maintenance, cost control, or air-gapped environments.
    llm_enabled: bool = True

    # Tier 2 — live cluster tools (requires in-cluster ServiceAccount with ACM RBAC)
    # Defaults to false; set true when running on the ACM hub cluster
    tier2_enabled: bool = False

    # Log level specifically for Tier 2 cluster tool functions (acm_cluster.py)
    # Set to "debug" to see all Search API queries, raw responses, ownership parsing
    tier2_log_level: str = "info"

    # Managed-cluster connectivity through OCM Cluster Proxy.
    # Override the endpoint for ACM/MCE or local port forwarding.
    cluster_proxy_base_url: str = (
        "https://cluster-proxy-addon-user."
        "open-cluster-management.svc.cluster.local:9092"
    )

    # Optional custom CA certificate. System trust is used when unset.
    cluster_proxy_ca_file: str | None = None

    # Server
    log_level: str = "info"


@lru_cache
def get_settings() -> Settings:
    return Settings()
