import ast

import pytest

from clale_core.source_format import IzoCodeProcessor


def test_context_kappa_intersection_and_is_verified():
    processor = IzoCodeProcessor()
    code = "def process_user_input(user_data):\n    result = eval(user_data)\n    return result\n"
    ctx = {
        "types": ["user_data", "result"],
        "architecture": ["def process_user_input"],
        "security": ["validate_input"],
        "style": ["def", "process_user_input", "user_data", "result", "eval"],
    }
    result = processor.process(code, ctx)
    assert 0 < result.kappa < 1
    assert "eval" in result.intersection["security"] or any(e["item"] == "eval" for e in result.errors)
    assert result.verified_code == code.replace("eval", "ast.literal_eval")
    assert any(f["type"] == "substitution" for f in result.fixes)
    assert ast.parse(result.verified_code)


def test_low_kappa_rejects_whole_generated_code():
    processor = IzoCodeProcessor()
    result = processor.process("totally_unrelated = object()", {
        "types": ["Entity", "Result"],
        "architecture": ["def approved_pipeline"],
        "security": ["validate_input"],
        "style": ["snake_case"],
    })
    assert result.kappa < 0.2
    assert result.verified_code == ""
    assert result.fixes[0]["type"] == "reject"
    assert result.i2_status is False


def test_syntax_error_is_classified_and_hash_is_stable():
    processor = IzoCodeProcessor()
    result = processor.process("def broken(", {"types": [], "architecture": [], "security": [], "style": []})
    assert any(e["type"] == "E_A" and e["item"] == "SYNTAX_ERROR" for e in result.errors)
    assert result.to_izo_hash() == result.to_izo_hash()


@pytest.mark.parametrize("bad", [-0.1, 1.1])
def test_processor_limits_are_valid(bad):
    with pytest.raises(ValueError):
        IzoCodeProcessor(kappa_min=bad)
