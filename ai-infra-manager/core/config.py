"""All settings in one place, read from ai-infra-manager/.env (or the environment).

Usage:  from core.config import settings
Check:  python -m core.config      (prints the settings, hides the password)
"""

from pathlib import Path
from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent      # ai-infra-manager/

Mode = Literal["manual", "recommend", "autonomous"]
ALLOWED_ACTIONS = ("scale_pods", "restart_pod", "rollback", "scale_nodes", "wait")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    # Data sources
    prometheus_url: str = "http://localhost:9090"
    aws_region: str = "ap-south-1"
    server_name_tag: str = "capstone-server"

    # Cluster objects (shared names)
    k8s_namespace: str = "demo"
    k8s_deployment: str = "web"
    asg_name: str = "capstone-workers"
    audit_bucket: str

    # Database
    database_url: str

    # Guardrails
    mode: Mode = "recommend"
    dry_run: bool = False
    min_pods: int = 1
    max_pods: int = 10
    min_nodes: int = 0
    max_nodes: int = 2
    cooldown_seconds: int = 120
    verify_after_seconds: int = 60

    @model_validator(mode="after")
    def check_limits(self):
        if not (1 <= self.min_pods <= self.max_pods):
            raise ValueError("need 1 <= MIN_PODS <= MAX_PODS")
        if not (0 <= self.min_nodes <= self.max_nodes):
            raise ValueError("need 0 <= MIN_NODES <= MAX_NODES")
        return self


settings = Settings()


if __name__ == "__main__":
    for key, value in settings.model_dump().items():
        if key == "database_url":
            value = value.split("@")[-1]          # hide user:password
        print(f"{key:22} {value}")
