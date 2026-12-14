"""Local, finite, hash-bound work queues; execution is always explicit.

The public names are loaded lazily so ``python -m tools.durable_queue.queue``
does not preload the executable module.
"""

__all__ = ["Queue", "QueueError", "QueueBusy", "ManifestError", "load_manifest",
           "canonical_sha256", "inputs_sha256", "task_definition_sha256"]


def __getattr__(name):
    if name in __all__:
        from . import queue
        return getattr(queue, name)
    raise AttributeError(name)
