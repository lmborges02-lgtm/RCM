"""Buffers limitados para a saída dos consoles, sem bloquear a leitura dos pipes."""
from collections import OrderedDict
from threading import Lock


class ConsoleOutputBuffer:
    def __init__(self, limit=65536):
        self.limit = limit
        self._items = OrderedDict()
        self._lock = Lock()

    def put(self, item):
        ident, pid, text = item
        key = (ident, pid)
        with self._lock:
            previous, dropped = self._items.pop(key, ('', 0))
            combined = previous + text
            excess = max(0, len(combined) - self.limit)
            self._items[key] = (combined[excess:], dropped + excess)

    def drain(self, budget=65536, per_console=16384):
        result = []
        with self._lock:
            for _ in range(len(self._items)):
                if budget <= 0: break
                key, (text, dropped) = self._items.popitem(last=False)
                count = min(len(text), per_console, budget)
                result.append((*key, text[:count], dropped))
                budget -= count
                if count < len(text):
                    self._items[key] = (text[count:], 0)
        return result
