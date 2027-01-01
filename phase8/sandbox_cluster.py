"""
Strategy Sandbox - Isolated Strategy Execution

Compatibility adapter for third-party strategy execution; no in-process code execution.
"""

import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from enum import Enum
from typing import Any, Callable, Dict, List, Optional
from enterprise.marketplace.sandbox import SandboxExecutor

logger = logging.getLogger(__name__)


class SandboxStatus(Enum):
    """Sandbox status"""
    READY = "ready"
    RUNNING = "running"
    TIMEOUT = "timeout"
    CRASHED = "crashed"
    KILLED = "killed"


@dataclass
class SandboxConfig:
    """Sandbox configuration"""
    # Resource limits
    max_cpu_seconds: float = 60
    max_memory_mb: int = 512
    max_file_size_mb: int = 50
    
    # Execution limits
    max_execution_time_seconds: float = 30
    max_trades: int = 1000
    
    # Network access
    allow_network: bool = False
    
    # Filesystem access
    allowed_paths: List[str] = field(default_factory=list)
    read_only: bool = True
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            "max_cpu_seconds": self.max_cpu_seconds,
            "max_memory_mb": self.max_memory_mb,
            "max_file_size_mb": self.max_file_size_mb,
            "max_execution_time_seconds": self.max_execution_time_seconds,
            "max_trades": self.max_trades,
            "allow_network": self.allow_network,
            "allowed_paths": self.allowed_paths,
            "read_only": self.read_only,
        }


@dataclass
class SandboxResult:
    """Result from sandbox execution"""
    success: bool
    output: str = ""
    error: str = ""
    status: SandboxStatus = SandboxStatus.READY
    
    # Execution stats
    execution_time_seconds: float = 0
    memory_used_mb: float = 0
    cpu_time_seconds: float = 0
    
    # Trade results
    trades_executed: int = 0
    signals_generated: List[Dict[str, Any]] = field(default_factory=list)
    
    # Safety
    resource_violations: List[str] = field(default_factory=list)
    blocked_operations: List[str] = field(default_factory=list)
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            "success": self.success,
            "status": self.status.value,
            "output": self.output[:1000] if self.output else "",
            "error": self.error[:1000] if self.error else "",
            "execution_time_seconds": self.execution_time_seconds,
            "memory_used_mb": self.memory_used_mb,
            "trades_executed": self.trades_executed,
            "resource_violations": self.resource_violations,
            "blocked_operations": self.blocked_operations,
        }


class StrategySandbox:
    """Legacy interface backed by the canonical third-party execution boundary."""
    def __init__(self, config: Optional[SandboxConfig] = None):
        self._config = config or SandboxConfig()
        self._active_sandboxes: Dict[str, Dict[str, Any]] = {}
        self._logger = logging.getLogger(f"{__name__}.Sandbox")
        self._executor = SandboxExecutor()
    
    def create_sandbox(self, strategy_id: str) -> str:
        """Create a new sandbox instance"""
        sandbox_id = str(uuid.uuid4())
        
        self._active_sandboxes[sandbox_id] = {
            "id": sandbox_id,
            "strategy_id": strategy_id,
            "created_at": datetime.now(timezone.utc),
            "status": SandboxStatus.READY,
            "config": self._config.to_dict(),
        }
        
        self._logger.info(f"Created sandbox: {sandbox_id}")
        return sandbox_id
    
    def execute_strategy(
        self,
        sandbox_id: str,
        strategy_code: str,
        market_data: List[Dict[str, Any]],
    ) -> SandboxResult:
        """No code runs in the host process. Preserve existing result shape."""
        sandbox = self._active_sandboxes.get(sandbox_id)
        if sandbox is None:
            return SandboxResult(success=False, status=SandboxStatus.CRASHED,
                                 error="Unknown sandbox")
        result = self._executor.execute(sandbox["strategy_id"], "unverified", strategy_code,
                                        input_data={"market_data": market_data})
        sandbox["status"] = SandboxStatus.CRASHED
        return SandboxResult(success=False, status=SandboxStatus.CRASHED,
                             error=result.error_message or "Execution unavailable",
                             blocked_operations=["Uncertified third-party execution"])

    def validate_strategy(self, strategy_code: str) -> tuple[bool, List[str]]:
        """Syntax alone is not proof of isolation or execution eligibility."""
        return False, ["Third-party strategy execution requires a certified isolated runner"]

    def get_sandbox_info(self, sandbox_id: str) -> Optional[Dict[str, Any]]:
        """Get sandbox information"""
        return self._active_sandboxes.get(sandbox_id)
    
    def destroy_sandbox(self, sandbox_id: str) -> bool:
        """Destroy a sandbox"""
        if sandbox_id in self._active_sandboxes:
            del self._active_sandboxes[sandbox_id]
            self._logger.info(f"Destroyed sandbox: {sandbox_id}")
            return True
        return False
