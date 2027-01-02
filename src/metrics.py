"""进程内性能指标（线程安全）

用于诊断页与回放基准：
- 分段耗时：count / mean / min / max / last / p95（毫秒）
- 计数器：帧差分跳过、稳定帧闸门放行等命中率

数据保存在进程内存中，重启清零；不落盘、不包含敏感信息。
"""

import threading
import time
from collections import deque
from typing import Dict


class MetricsCollector:
    """线程安全的轻量指标收集器"""

    def __init__(self, recent_size: int = 200):
        self._lock = threading.Lock()
        self._recent_size = max(1, int(recent_size))
        self._stages: Dict[str, dict] = {}
        self._counters: Dict[str, int] = {}
        self._started_at = time.time()

    def record(self, stage: str, seconds) -> None:
        """记录一次阶段耗时（秒）"""
        try:
            value = float(seconds)
        except (TypeError, ValueError):
            return
        if value != value or value < 0:  # NaN / 负数
            return

        with self._lock:
            entry = self._stages.get(stage)
            if entry is None:
                entry = {
                    'count': 0, 'total': 0.0, 'min': value, 'max': value,
                    'last': value, 'recent': deque(maxlen=self._recent_size),
                }
                self._stages[stage] = entry
            entry['count'] += 1
            entry['total'] += value
            entry['min'] = min(entry['min'], value)
            entry['max'] = max(entry['max'], value)
            entry['last'] = value
            entry['recent'].append(value)

    def count(self, name: str, amount: int = 1) -> None:
        """计数器累加"""
        with self._lock:
            self._counters[name] = self._counters.get(name, 0) + int(amount)

    def get(self, name: str) -> int:
        with self._lock:
            return self._counters.get(name, 0)

    def ratio(self, numerator: str, denominator: str) -> float:
        """numerator / denominator，分母为 0 时返回 0"""
        den = self.get(denominator)
        return (self.get(numerator) / den) if den else 0.0

    def stage_stats(self) -> Dict[str, dict]:
        """各阶段耗时统计（毫秒）"""
        with self._lock:
            result = {}
            for name, entry in self._stages.items():
                recent = sorted(entry['recent'])
                if recent:
                    idx = int(round(0.95 * (len(recent) - 1)))
                    p95 = recent[idx]
                else:
                    p95 = 0.0
                count = entry['count']
                result[name] = {
                    'count': count,
                    'mean_ms': (entry['total'] / count * 1000.0) if count else 0.0,
                    'total_ms': entry['total'] * 1000.0,
                    'min_ms': entry['min'] * 1000.0,
                    'max_ms': entry['max'] * 1000.0,
                    'last_ms': entry['last'] * 1000.0,
                    'p95_ms': p95 * 1000.0,
                }
            return result

    def snapshot(self) -> dict:
        """诊断页使用的完整快照"""
        with self._lock:
            counters = dict(self._counters)
        return {
            'stages': self.stage_stats(),
            'counters': counters,
            'uptime_sec': round(time.time() - self._started_at, 1),
        }

    def reset(self) -> None:
        """清空全部统计（测试或重新开始分析时使用）"""
        with self._lock:
            self._stages.clear()
            self._counters.clear()
            self._started_at = time.time()


# 进程级全局实例
metrics = MetricsCollector()
