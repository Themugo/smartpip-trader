"""
Sandbox Executor

Compatibility interface for third-party execution. Raw-code execution is disabled until an independently isolated runner is certified.
"""

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from enum import Enum
from typing import Any, Dict, List, Optional, Callable


class ExecutionStatus(Enum):
    """Execution status"""
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"


class ExecutionPolicy(Enum):
    """Security policies for execution"""
    STRICT = "strict"  # Maximum isolation
    MODERATE = "moderate"  # Balanced security
    PERMISSIVE = "permissive"  # For trusted plugins


@dataclass
class ExecutionResult:
    """Result of plugin execution"""
    execution_id: str
    status: ExecutionStatus
    plugin_id: str
    version: str
    
    # Timing
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    completed_at: Optional[datetime] = None
    duration_ms: int = 0
    
    # Output
    stdout: str = ""
    stderr: str = ""
    return_code: int = 0
    
    # Resource usage
    memory_mb: float = 0
    cpu_time_ms: int = 0
    
    # Error
    error_message: Optional[str] = None
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            "execution_id": self.execution_id,
            "status": self.status.value,
            "plugin_id": self.plugin_id,
            "version": self.version,
            "duration_ms": self.duration_ms,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "return_code": self.return_code,
            "memory_mb": self.memory_mb,
            "error_message": self.error_message,
        }


@dataclass
class ResourceLimit:
    """Resource limits for execution"""
    max_memory_mb: int = 512
    max_cpu_seconds: int = 60
    max_execution_seconds: int = 300
    max_disk_mb: int = 100
    max_network_calls: int = 0  # 0 = no network
    allow_file_system: bool = False
    allow_subprocess: bool = False
    allowed_paths: List[str] = field(default_factory=list)


class SandboxExecutor:
    """
    Authoritative fail-closed third-party execution boundary.

    The previous host subprocess inherited the application's environment and
    did not implement OS/network isolation. No configuration flag can enable
    it. Preserve the interface and execution records for a future certified
    isolated runner.
    """
    
    def __init__(
        self,
        policy: ExecutionPolicy = ExecutionPolicy.STRICT,
        work_dir: Optional[str] = None,
    ):
        self._policy = policy
        self._work_dir = work_dir
        self._executions: Dict[str, ExecutionResult] = {}
        
        # Set default limits based on policy
        self._default_limits = {
            ExecutionPolicy.STRICT: ResourceLimit(
                max_memory_mb=256,
                max_cpu_seconds=30,
                max_execution_seconds=60,
                max_disk_mb=50,
                max_network_calls=0,
                allow_file_system=False,
                allow_subprocess=False,
            ),
            ExecutionPolicy.MODERATE: ResourceLimit(
                max_memory_mb=512,
                max_cpu_seconds=60,
                max_execution_seconds=300,
                max_disk_mb=100,
                max_network_calls=10,
                allow_file_system=True,
                allow_subprocess=False,
            ),
            ExecutionPolicy.PERMISSIVE: ResourceLimit(
                max_memory_mb=1024,
                max_cpu_seconds=300,
                max_execution_seconds=600,
                max_disk_mb=500,
                max_network_calls=100,
                allow_file_system=True,
                allow_subprocess=True,
            ),
        }
    
    def execute(
        self,
        plugin_id: str,
        version: str,
        code: str,
        language: str = "python",
        input_data: Optional[Dict[str, Any]] = None,
        limits: Optional[ResourceLimit] = None,
        timeout: Optional[int] = None,
    ) -> ExecutionResult:
        """Return a recorded, honest refusal without running or storing submitted source."""
        execution_id = f"exec_{uuid.uuid4().hex[:12]}"
        result = ExecutionResult(
            execution_id=execution_id, status=ExecutionStatus.FAILED,
            plugin_id=plugin_id, version=version, completed_at=datetime.now(timezone.utc),
            return_code=1, error_message="Third-party code execution requires a certified isolated runner",
        )
        self._executions[execution_id] = result
        return result

    def execute_strategy(
        self,
        plugin_id: str,
        version: str,
        strategy_code: str,
        market_data: Dict[str, Any],
        parameters: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Apply the same boundary; do not substitute a canned strategy."""
        result = self.execute(plugin_id, version, strategy_code, input_data={
            "market_data": market_data, "parameters": parameters,
        })
        return {"success": False, "error": result.error_message,
                "execution_id": result.execution_id}

    def get_execution(self, execution_id: str) -> Optional[ExecutionResult]:
        """Get execution result by ID"""
        return self._executions.get(execution_id)
    
    def cancel_execution(self, execution_id: str) -> bool:
        """Cancel a running execution"""
        result = self._executions.get(execution_id)
        if result and result.status == ExecutionStatus.RUNNING:
            result.status = ExecutionStatus.CANCELLED
            result.completed_at = datetime.now(timezone.utc)
            return True
        return False
    
    def cleanup_old_executions(self, max_age_hours: int = 24) -> int:
        """Remove old execution records"""
        cutoff = datetime.now(timezone.utc) - timedelta(hours=max_age_hours)
        to_remove = [
            eid for eid, result in self._executions.items()
            if result.completed_at and result.completed_at < cutoff
        ]
        
        for eid in to_remove:
            del self._executions[eid]
        
        return len(to_remove)
