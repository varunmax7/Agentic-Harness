from roc.harness.llm_router import build_router


def test_healing_off_router_has_no_fallbacks() -> None:
    router = build_router(llm_mode="oracle", healing=False)
    assert router.settings().fallbacks in (None, [])
    assert router.settings().allowed_fails_policy is None


def test_healing_on_router_has_fallbacks() -> None:
    router = build_router(llm_mode="oracle", healing=True)
    assert router.settings().fallbacks == [{"primary": ["secondary", "local"]}]


def test_oracle_router_never_leaves_the_machine() -> None:
    router = build_router(llm_mode="oracle", healing=True)
    response = router.completion(
        model="primary", messages=[{"role": "user", "content": "hi"}], mock_response='{"a": 1}'
    )
    assert response.choices[0].message.content == '{"a": 1}'


def test_live_router_requires_models_config() -> None:
    import pytest

    with pytest.raises(ValueError):
        build_router(llm_mode="live", healing=True, models=None)
