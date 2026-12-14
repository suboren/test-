import threading
from collections import defaultdict, deque
from typing import Deque, Dict, List

from google.genai import types


class ConversationMemoryManager:
    """依 LINE user_id 隔離的多輪對話記憶。

    - 每位使用者最多保留 max_turns 輪（一問一答為一輪）
    - 綁定保單改變時自動清空，避免把 A 保單的對話帶進 B 保單的問答
    - Webhook 事件在背景執行緒處理，所有操作都上鎖
    """

    def __init__(self, max_turns: int = 6):
        self.max_messages = max(1, max_turns) * 2
        self._histories: Dict[str, Deque[types.Content]] = defaultdict(
            lambda: deque(maxlen=self.max_messages)
        )
        self._bound_policy_id: Dict[str, str] = {}
        self._lock = threading.RLock()

    def sync_policy_context(self, user_id: str, policy_id: str) -> bool:
        """回傳 True 表示因切換保單而清空了記憶。"""
        with self._lock:
            prev_policy = self._bound_policy_id.get(user_id)
            cleared = bool(prev_policy and prev_policy != policy_id)
            if cleared:
                self._histories[user_id].clear()
            self._bound_policy_id[user_id] = policy_id
            return cleared

    def get_history(self, user_id: str) -> List[types.Content]:
        with self._lock:
            return list(self._histories[user_id])

    def append_turn(self, user_id: str, user_text: str, assistant_text: str) -> None:
        with self._lock:
            history = self._histories[user_id]
            history.append(
                types.Content(role="user", parts=[types.Part.from_text(text=user_text)])
            )
            history.append(
                types.Content(role="model", parts=[types.Part.from_text(text=assistant_text)])
            )

    def clear(self, user_id: str) -> None:
        with self._lock:
            self._histories.pop(user_id, None)
            self._bound_policy_id.pop(user_id, None)
