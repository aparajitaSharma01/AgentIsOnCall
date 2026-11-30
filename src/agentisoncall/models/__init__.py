from ..config import settings


def get_model(name: str, temperature: float = 0.0):
    """large | small | small-ft | rules | anthropic:<model> | openai:<model>"""
    if name == "rules":
        from .rules import RuleBasedModel
        return RuleBasedModel()
    if name == "large" or name.startswith("anthropic:"):
        from .anthropic_model import AnthropicModel
        return AnthropicModel(name.split(":", 1)[1] if ":" in name else settings.large_model, temperature=temperature)
    from .openai_compat import OpenAICompatModel
    if name == "small":
        return OpenAICompatModel(settings.small_base_url, settings.small_base_model, temperature=temperature)
    if name == "small-ft":
        return OpenAICompatModel(settings.small_base_url, settings.small_ft_model, temperature=temperature)
    if name.startswith("openai:"):
        return OpenAICompatModel(settings.small_base_url, name.split(":", 1)[1], temperature=temperature)
    raise ValueError(f"unknown model '{name}'")
