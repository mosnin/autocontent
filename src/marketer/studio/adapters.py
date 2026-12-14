"""Studio adapters over the providers Marketer already calls.

Each adapter is a thin wrapper: the provider module keeps its own retries,
safety handling, billing gate and pricing, and the adapter only maps a
``GenerationRequest`` onto it. Nothing here reads or holds a key beyond
asking whether the deployment has one.

  image  openai      services.openai_images.generate_keyframe (gpt-image-1)
  video  xai         services.grok_imagine.animate (Grok Imagine, from a still)
  voice  openai      services.openai_tts.synthesize
  voice  elevenlabs  services.elevenlabs_tts.synthesize
  copy   openai      the article writer's client and pricing (articles.llm)

The order within a kind is the preference when the caller names no provider.
"""
from __future__ import annotations

from decimal import Decimal

from ..config import settings
from .port import (
    CostMeter,
    Generated,
    GenerationRefused,
    GenerationRequest,
    Kind,
    NotConfigured,
    StudioAdapter,
)

MAX_COPY_CHARS = 4000


class OpenAIImage:
    provider = "openai"
    kind: Kind = "image"

    def configured(self) -> bool:
        return bool(settings.openai_api_key)

    def model(self) -> str:
        from ..services import openai_images

        return openai_images.SKU

    def estimate_usd(self, prompt: str) -> Decimal:
        from ..services import openai_images
        from ..services.openai_pricing import image_cost

        return image_cost("medium", size=openai_images.SIZE_9_16)

    async def generate(self, req: GenerationRequest, meter: CostMeter) -> Generated:
        from ..services import openai_images

        out = req.out_dir / "image.png"
        await openai_images.generate_keyframe(req.prompt, out, spend=meter)
        return Generated(self.provider, self.model(), meter.total_usd, path=out)


class GrokVideo:
    provider = "xai"
    kind: Kind = "video"

    def configured(self) -> bool:
        return bool(settings.xai_api_key)

    def model(self) -> str:
        from ..services import grok_imagine

        return grok_imagine.SKU

    def estimate_usd(self, prompt: str) -> Decimal:
        from ..services.xai_pricing import imagine_video_cost

        return imagine_video_cost(5.0)

    async def generate(self, req: GenerationRequest, meter: CostMeter) -> Generated:
        from ..services import grok_imagine

        if req.source_image is None or not req.source_image.is_file():
            raise GenerationRefused("a video starts from a still: generate an image first and pass it")
        out = req.out_dir / "video.mp4"
        await grok_imagine.animate(req.source_image, req.prompt, out, spend=meter)
        return Generated(self.provider, self.model(), meter.total_usd, path=out)


class OpenAIVoice:
    provider = "openai"
    kind: Kind = "voice"

    def configured(self) -> bool:
        return bool(settings.openai_api_key)

    def model(self) -> str:
        from ..services import openai_tts

        return openai_tts.SKU

    def estimate_usd(self, prompt: str) -> Decimal:
        from ..services.openai_pricing import tts_cost_estimated

        return tts_cost_estimated(len(prompt))

    async def generate(self, req: GenerationRequest, meter: CostMeter) -> Generated:
        from ..services import openai_tts

        out = req.out_dir / "voice.wav"
        await openai_tts.synthesize(req.prompt, out, voice=req.voice or openai_tts.DEFAULT_VOICE,
                                    spend=meter)
        return Generated(self.provider, self.model(), meter.total_usd, path=out)


class ElevenLabsVoice:
    provider = "elevenlabs"
    kind: Kind = "voice"

    def configured(self) -> bool:
        from ..services import elevenlabs_tts

        return elevenlabs_tts.enabled()

    def model(self) -> str:
        return settings.elevenlabs_model_id

    def estimate_usd(self, prompt: str) -> Decimal:
        from ..services import elevenlabs_tts

        return elevenlabs_tts.tts_cost(len(prompt))

    async def generate(self, req: GenerationRequest, meter: CostMeter) -> Generated:
        from ..services import elevenlabs_tts

        out = req.out_dir / "voice.wav"
        await elevenlabs_tts.synthesize(req.prompt, out, voice_id=req.voice, spend=meter)
        return Generated(self.provider, self.model(), meter.total_usd, path=out)


class OpenAICopy:
    """Marketing copy from a brief, on the article writer's model and client."""

    provider = "openai"
    kind: Kind = "copy"

    def configured(self) -> bool:
        return bool(settings.openai_api_key)

    def model(self) -> str:
        return settings.article_writer_model

    def estimate_usd(self, prompt: str) -> Decimal:
        from ..services.openai_pricing import LLM_CALL_ESTIMATE_USD

        return LLM_CALL_ESTIMATE_USD

    async def generate(self, req: GenerationRequest, meter: CostMeter) -> Generated:
        from ..articles import llm
        from ..billing.gates import raise_if_unbilled
        from ..services.openai_pricing import LLM_CALL_ESTIMATE_USD, llm_cost

        raise_if_unbilled()
        await meter.ensure_can_spend(LLM_CALL_ESTIMATE_USD)
        model = self.model()
        resp = await llm._oai().chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": (
                    "You write marketing copy. Answer with the copy only, no preamble, "
                    "no quotation marks around it, and no em or en dashes.")},
                {"role": "user", "content": req.prompt},
            ],
        )
        usage = getattr(resp, "usage", None)
        in_tok = int(getattr(usage, "prompt_tokens", 0) or 0)
        out_tok = int(getattr(usage, "completion_tokens", 0) or 0)
        await meter.log(provider=self.provider, sku=f"llm:{model}",
                        units=Decimal(in_tok + out_tok), cost_usd=llm_cost(model, in_tok, out_tok))
        text = llm.strip_ai_dashes((resp.choices[0].message.content or "").strip())
        if not text:
            raise GenerationRefused("the model returned no copy")
        return Generated(self.provider, model, meter.total_usd, text=text[:MAX_COPY_CHARS])


ADAPTERS: tuple[StudioAdapter, ...] = (
    OpenAIImage(), GrokVideo(), OpenAIVoice(), ElevenLabsVoice(), OpenAICopy(),
)


def adapter_for(
    kind: Kind, provider: str | None = None, adapters: tuple[StudioAdapter, ...] | None = None,
) -> StudioAdapter:
    """The first configured adapter for the kind (and provider, if named)."""
    pool = [a for a in (adapters if adapters is not None else ADAPTERS)
            if a.kind == kind and (provider is None or a.provider == provider)]
    for a in pool:
        if a.configured():
            return a
    if provider is not None:
        raise NotConfigured(f"{provider} is not configured for {kind}")
    raise NotConfigured(f"no {kind} provider is configured")


def catalog(adapters: tuple[StudioAdapter, ...] | None = None) -> list[dict[str, object]]:
    """Every adapter, and whether this deployment holds its key. Never the key."""
    return [{"kind": a.kind, "provider": a.provider, "model": a.model(), "configured": a.configured()}
            for a in (adapters if adapters is not None else ADAPTERS)]


__all__ = ["ADAPTERS", "adapter_for", "catalog"]
