"""Diagnóstico temporário: gera os clipes de voz de um Reel e guarda o bruto e o limpo para análise.

Uso: POST_ID=... python -m agent._diag_voz
Não faz parte do fluxo normal; é apagado depois do diagnóstico.
"""
import json
import os
from pathlib import Path

from .config import QUEUE
from .narracao import falas, _cfg, modelos_tts, _uma_chamada, _limpa, _duracao


def main():
    pid = os.environ["POST_ID"].strip()
    roteiro = json.loads((QUEUE / pid / "reel_roteiro.json").read_text(encoding="utf-8"))["roteiro"]
    t = falas(roteiro)
    texts = [t["hook"]] + [b["texto"] for b in t["beats"] if b.get("texto")]
    if t.get("cta"):
        texts.append(t["cta"])
    key = os.environ["GEMINI_API_KEY"]
    voz, grave = _cfg()
    modelos = modelos_tts(key)
    out = Path("_diag_voz")
    out.mkdir(exist_ok=True)
    print("modelos:", modelos[:3], "voz:", voz, "grave:", grave, flush=True)
    for i, texto in enumerate(texts, 1):
        raw = out / f"raw_{i:02d}.wav"
        clean = out / f"clean_{i:02d}.wav"
        _uma_chamada(key, modelos[0], voz, texto, raw)
        _limpa(raw, clean, grave)
        print(f"[diag] {i}: {_duracao(raw):.2f}s bruto -> {_duracao(clean):.2f}s limpo | {texto}", flush=True)
    (out / "textos.json").write_text(json.dumps(texts, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
