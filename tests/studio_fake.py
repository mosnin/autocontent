"""An offline Studio adapter for tests only. It never ships in the app: the
app's adapters call real providers, and with no key they refuse."""
from __future__ import annotations

from decimal import Decimal

from marketer.studio.port import CostMeter, Generated, GenerationRequest, Kind


class FakeAdapter:
    def __init__(self, kind: Kind = "copy", provider: str = "fake", *, cost: str = "0.0420",
                 configured: bool = True, fail_after_spend: bool = False) -> None:
        self.kind = kind
        self.provider = provider
        self.cost = Decimal(cost)
        self._configured = configured
        self.fail_after_spend = fail_after_spend
        self.calls: list[GenerationRequest] = []

    def configured(self) -> bool:
        return self._configured

    def model(self) -> str:
        return "fake-model-1"

    def estimate_usd(self, prompt: str) -> Decimal:
        return self.cost

    async def generate(self, req: GenerationRequest, meter: CostMeter) -> Generated:
        self.calls.append(req)
        await meter.ensure_can_spend(self.cost)
        await meter.log(provider=self.provider, sku="fake", units=Decimal(1), cost_usd=self.cost)
        if self.fail_after_spend:
            raise RuntimeError("provider broke after charging")
        if self.kind == "copy":
            return Generated(self.provider, self.model(), meter.total_usd, text=f"copy for {req.prompt}")
        out = req.out_dir / f"{self.kind}.bin"
        out.write_bytes(b"fake")
        return Generated(self.provider, self.model(), meter.total_usd, path=out)
