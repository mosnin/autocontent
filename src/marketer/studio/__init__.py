"""The Studio: image, video, voice and copy generation behind one port.

``port`` is the provider-neutral interface, ``adapters`` wraps the providers
Marketer already calls (OpenAI images, Grok Imagine, OpenAI and ElevenLabs
voices, the OpenAI writer) behind it, ``service`` records every generation as
a ``studio_assets`` row, and ``variants`` grades variants on recorded numbers.
"""
