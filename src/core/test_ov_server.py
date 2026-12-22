"""Self-check for the OpenVINO server with a fake model: python -m src.core.test_ov_server"""
import sys
import tempfile
import threading
import types
from pathlib import Path

import requests

from src.core import llm_client, ov_server

MODEL = "Qwen3-8B-int4-ov"
prompts = []


class FakeTokenizer:
    def encode(self, text):
        return types.SimpleNamespace(input_ids=types.SimpleNamespace(shape=(1, len(text.split()))))

    def get_eos_token_id(self):
        return 1


class FakePipe:
    def __init__(self, path, device, **_kwargs):
        pass

    def get_tokenizer(self):
        return FakeTokenizer()

    def generate(self, prompt, generation_config, streamer):
        prompts.append(prompt)
        if hasattr(generation_config, "structured_output_config"):
            raise RuntimeError("constrained output not supported")
        for piece in (["Sure: ", '{"a": ', "1}"] if "JSON schema" in prompt else ["Hello ", "there"]):
            if streamer(piece):
                break


class FakeConfig:
    def set_eos_token_id(self, _token):
        pass


def main() -> None:
    sys.modules["openvino_genai"] = types.SimpleNamespace(
        LLMPipeline=FakePipe, VLMPipeline=FakePipe, GenerationConfig=FakeConfig,
        StructuredOutputConfig=lambda json_schema: json_schema)
    with tempfile.TemporaryDirectory() as tmp:
        models = Path(tmp) / "ov_llm"
        (models / MODEL).mkdir(parents=True)
        (models / MODEL / "openvino_model.xml").touch()
        llm_client.OV_MODELS_DIR = ov_server.OV_MODELS_DIR = models

        server = ov_server.Server(("127.0.0.1", 0), ov_server.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}"

        client = llm_client.LocalLLMClient()
        client._refresh_config = lambda: None
        client.base_url, client.model, client.use_gpu, client.think = url, MODEL, True, False

        assert client.generate_text("Hi", system_prompt="Be brief") == "Hello there"
        assert prompts[-1].startswith("<|im_start|>system\nBe brief<|im_end|>\n<|im_start|>user\nHi")
        assert prompts[-1].endswith("<|im_start|>assistant\n<think>\n\n</think>\n\n")
        assert client.generate_json("Hi", {"type": "object"}) == {"a": 1}

        chat = {"model": MODEL, "messages": [{"role": "user", "content": "Hi"}], "think": True, "stream": False}
        assert requests.post(f"{url}/api/chat", json=chat, timeout=5).json()["message"]["content"] == "Hello there"
        assert prompts[-1].endswith("<|im_start|>assistant\n")
        raw = {"model": MODEL, "prompt": "as is", "raw": True, "stream": False}
        assert requests.post(f"{url}/api/generate", json=raw, timeout=5).json()["response"] == "Hello there"
        assert prompts[-1] == "as is"

        assert requests.get(f"{url}/api/ps", timeout=5).json()["models"][0]["size_vram"] == 1
        assert requests.post(f"{url}/api/chat", json={**chat, "model": "../x"}, timeout=5).status_code == 500
        try:
            client.model = "missing"
            client.generate_text("Hi")
            raise AssertionError("a missing model must raise")
        except RuntimeError as exc:
            assert "missing" in str(exc)
        server.shutdown()
    print("[OK] ov_server self-check passed")


if __name__ == "__main__":
    main()
