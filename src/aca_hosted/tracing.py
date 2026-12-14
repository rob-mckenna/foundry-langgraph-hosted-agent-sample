from langchain_azure_ai.callbacks.tracers import AzureAIOpenTelemetryTracer


class SafeErrorTracer(AzureAIOpenTelemetryTracer):
    """Keep exception messages out of telemetry, including model error spans."""

    @staticmethod
    def _redacted(error: BaseException) -> RuntimeError:
        return RuntimeError(f"{type(error).__name__}: details redacted")

    def on_llm_error(self, error, **kwargs):
        return super().on_llm_error(self._redacted(error), **kwargs)

    def on_chain_error(self, error, **kwargs):
        return super().on_chain_error(self._redacted(error), **kwargs)

    def on_tool_error(self, error, **kwargs):
        return super().on_tool_error(self._redacted(error), **kwargs)

    def on_retriever_error(self, error, **kwargs):
        return super().on_retriever_error(self._redacted(error), **kwargs)
