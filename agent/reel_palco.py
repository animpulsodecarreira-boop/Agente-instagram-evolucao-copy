"""Reel no estilo "palco": uma plataforma flutuante sobre um fundo low poly, o mascote (cubo azul, gravata âmbar) e cartões
que entram a cada cena, com legenda em karaokê. Tudo é desenhado por código no Chromium, quadro a quadro.

O roteiro é o mesmo do Reel de gancho (gancho, palavra de destaque, cenas com rótulo/antes/texto/apoio e chamada final):
- o gancho vira o título grande no topo, com a palavra de destaque em âmbar;
- cada cena vira um cartão (esquerda e direita, alternando); o rótulo define a cor do cabeçalho (vermelho = erro/mito,
  azul = certo/ação, âmbar = explicação) e a reação do mascote (balança a cabeça, comemora, aponta, pensa);
- cena com "antes": o cartão mostra a versão fraca, risca e troca pela melhor;
- as palavras da cena aparecem em karaokê na parte de baixo; a chamada final fecha o vídeo.
Se algo falhar aqui, o chamador cai no Reel de gancho (reel_gancho.py), que é mais simples.
"""
import hashlib
import html
import json
import random
import re
from pathlib import Path

from playwright.sync_api import sync_playwright

from .config import ASSETS, LINK_LABEL
from .estilo import avisos_cta
from .render_v2 import clean
from .reel_gancho import limpar_campos_formato

FPS = 24
MAX_TOTAL = 32.0     # segundos: acima disso o robô tira o texto de apoio e comprime as cenas
READ = 4.0           # palavras por segundo na leitura
CAPS = re.compile(r"\b([A-ZÁÉÍÓÚÂÊÔÃÕÇ]{4,})\b")
REACOES = {"no": {"MITO", "O ERRO", "EVITE", "POR QUE ATRAPALHA"},
           "celebrate": {"VERDADE", "CORRIJA ASSIM", "DEPOIS", "HOJE", "ANTES / DEPOIS"},
           "point": {"FAÇA ASSIM", "FAÇA ISSO", "NA PRÁTICA", "COMO RESPONDER"},
           "think": {"POR QUÊ", "O QUE ELE QUER SABER", "A VIRADA", "RESPOSTA CURTA"}}


def _t(x):
    return re.sub(r"\s+", " ", clean(x or "")).strip()


def _w(x):
    return len(_t(x).split())


def _reacao(rotulo, tem_antes):
    if tem_antes:
        return "celebrate"
    if re.fullmatch(r"\d", rotulo):
        return "point"
    for nome, conj in REACOES.items():
        if rotulo in conj:
            return nome
    return "nod"


def _hook_html(gancho, destaque):
    s = html.escape(gancho)
    d = _t(destaque).strip(".,!?:;")
    if d:
        s = re.sub(re.escape(html.escape(d)), lambda m: f'<span class="u">{m.group(0)}</span>', s, count=1, flags=re.I)
    return s


# Pool de animações do estilo "palco": a cada Reel novo o robô sorteia uma ao acaso. Para colocar
# novas animações (as que o Claude vai implementar depois), crie o render correspondente e cadastre
# aqui; a variante ainda não implementada cai no fallback "plano".
ANIMACOES_PALCO = ["plano", "cena_passos_mascote", "cena_pergunta_mascote", "cena_quadro_checklist", "cena_quadro_fluxo"]


def escolher_animacao(roteiro=None, rng=None):
    """Sorteia a animação do palco para este Reel a partir do pool (aleatório por padrão).
    A cena de pergunta só tem espaço para a pergunta e a resposta: se o roteiro tiver mais cenas (ou uma chamada),
    ela fica fora do sorteio para nenhuma fala ficar de fora (dá para forçar com REEL_ANIMACAO)."""
    pool = list(ANIMACOES_PALCO)
    if roteiro is not None:
        cenas = [c for c in (roteiro.get("cenas") or []) if c.get("texto")]
        if len(cenas) != 2 or (roteiro.get("chamada") or "").strip():
            pool = [a for a in pool if a != "cena_pergunta_mascote"]
    return (rng or random).choice(pool)


def _palavras(texto, ini, fim):
    """Tempo de cada palavra em karaokê: distribuído pelo número de letras entre ini e fim."""
    ws = _t(texto).split()
    if not ws:
        return []
    pesos = [max(2, len(re.sub(r"\W", "", w))) + 1 for w in ws]
    total, t, out = float(sum(pesos)), ini, []
    for w, p in zip(ws, pesos):
        d = (fim - ini) * p / total
        out.append({"w": w, "t0": round(t, 3), "t1": round(t + d, 3), "hl": bool(CAPS.fullmatch(re.sub(r"[.,!?:;]+$", "", w)))})
        t += d
    return out


def _palavras_voz(texto, ini, dur, caminho):
    """Karaokê ancorado na voz: usa os trechos com som do clipe para marcar onde cada palavra começa.
    As palavras são divididas entre os trechos na proporção da duração de cada um e, dentro dele, pelo tamanho da palavra.
    Se o clipe não puder ser lido, cai na estimativa por letras."""
    base = _palavras(texto, 0.0, 1.0)
    if not base:
        return []
    try:
        from .narracao import _analisa
        r = _analisa(caminho)
    except Exception:
        r = None
    if not r:
        return _palavras(texto, ini, ini + max(dur, 0.4))
    _a, _taxa, _fr, _db, _pico, brutos = r
    runs = [(i * 0.01, j * 0.01) for i, j in brutos if (j - i) * 0.01 >= 0.1]
    if not runs:
        return _palavras(texto, ini, ini + max(dur, 0.4))
    total_voz = sum(b - a for a, b in runs)
    pesos = [max(2, len(re.sub(r"\W", "", w["w"]))) + 1 for w in base]
    soma = float(sum(pesos))
    cortes, acc = [], 0.0
    for a, b in runs:
        acc += b - a
        cortes.append(acc / total_voz)
    grupos = [[] for _ in runs]
    meio = 0.0
    for i, p in enumerate(pesos):
        frac = (meio + p / 2) / soma
        meio += p
        g = 0
        while g < len(cortes) - 1 and frac > cortes[g]:
            g += 1
        grupos[g].append(i)
    tempos = [None] * len(base)
    for g, idxs in enumerate(grupos):
        if not idxs:
            continue
        a, b = runs[g]
        peso = sum(pesos[i] for i in idxs)
        t = a
        for i in idxs:
            d = (b - a) * pesos[i] / peso
            tempos[i] = (t, t + d)
            t += d
    return [{"w": w["w"], "t0": round(ini + tempos[i][0], 3), "t1": round(ini + tempos[i][1], 3), "hl": w["hl"]}
            for i, w in enumerate(base)]


def _duracoes(cenas, chamada, gancho, com_apoio):
    hook = max(2.2, round(_w(gancho) / 3.8 + 0.9, 2))
    beats = []
    for c in cenas:
        antes, texto, apoio = _t(c.get("antes")), _t(c.get("texto")), _t(c.get("apoio")) if com_apoio else ""
        if antes:
            swap = max(1.5, round(_w(antes) / READ + 1.1, 2))
            beats.append((swap + max(1.9, round(_w(texto) / READ + 0.9, 2)), swap))
        else:
            beats.append((max(2.4, round(_w(texto) / READ + 0.9 + (_w(apoio) / 5.0 if apoio else 0), 2)), 0.0))
    cta = max(2.6, round(_w(chamada) / 3.6 + 1.0, 2))
    return hook, beats, cta


def _chamada_segura(texto):
    """Roteiro antigo com chamada de palavra-chave não volta a publicar: troca por uma ação simples."""
    return "Salva para conferir depois." if avisos_cta(texto) else texto


def montar_dados(roteiro, mostrar_link=False, audios=None):
    if audios:
        return _montar_narrado(roteiro, mostrar_link, audios)
    gancho, chamada = _t(roteiro["gancho"]), _chamada_segura(_t(roteiro["chamada"]))
    cenas = [c for c in roteiro["cenas"] if _t(c.get("texto"))]
    com_apoio = True
    hook, beats, cta = _duracoes(cenas, chamada, gancho, com_apoio)
    if hook + sum(d for d, _ in beats) + cta > MAX_TOTAL:
        com_apoio = False
        hook, beats, cta = _duracoes(cenas, chamada, gancho, com_apoio)
    fator = 1.0
    soma = sum(d for d, _ in beats)
    if hook + soma + cta > MAX_TOTAL:
        fator = max(0.75, (MAX_TOTAL - hook - cta) / soma)
    out_beats, caps, t = [], [], hook
    for i, (c, (dur, swap)) in enumerate(zip(cenas, beats)):
        dur, swap = round(dur * fator, 3), round(swap * fator, 3)
        antes, texto = _t(c.get("antes")), _t(c.get("texto"))
        apoio = _t(c.get("apoio")) if com_apoio else ""
        rot = _t(c.get("rotulo")).upper()
        out_beats.append({"t0": round(t, 3), "t1": round(t + dur, 3), "rotulo": rot, "antes": antes, "texto": texto, "apoio": apoio,
                          "side": -1 if i % 2 == 0 else 1, "react": _reacao(rot, bool(antes)), "swap": swap})
        ini = t + (swap + 0.2 if antes else 0.3)
        fim = t + dur - (0.2 if antes else dur * 0.15)
        caps.append({"ini": round(ini - 0.05, 3), "fim": round(t + dur, 3), "words": _palavras(texto, ini, max(fim, ini + 0.8))})
        t += dur
    out_cta = {"t0": round(t, 3), "t1": round(t + cta, 3), "texto": chamada}
    caps.append({"ini": round(t + 0.1, 3), "fim": out_cta["t1"], "words": _palavras(chamada, t + 0.2, t + cta - 0.3)})
    return {"hook": {"html": _hook_html(gancho, roteiro.get("destaque", "")), "dur": hook}, "beats": out_beats, "cta": out_cta,
            "caps": caps, "total": round(t + cta, 3), "link": bool(mostrar_link), "link_label": LINK_LABEL}


def _blocos(texto, ini, dur, caminho=None):
    """Legendas de narração em karaokê: blocos de até 6 palavras, quebrando na pontuação, cada palavra no ritmo da voz."""
    ps = _palavras_voz(texto, ini, dur, caminho) if caminho else _palavras(texto, ini, ini + max(dur, 0.4))
    blocos, cur = [], []
    for w in ps:
        cur.append(w)
        if len(cur) >= 6 or (re.search(r"[.!?:;,]$", w["w"]) and len(cur) >= 3):
            blocos.append(cur)
            cur = []
    if cur:
        if blocos and len(cur) <= 2 and len(blocos[-1]) + len(cur) <= 8:
            blocos[-1] += cur
        else:
            blocos.append(cur)
    out = []
    for i, b in enumerate(blocos):
        prox = blocos[i + 1][0]["t0"] if i + 1 < len(blocos) else b[-1]["t1"] + 0.2
        out.append({"ini": round(b[0]["t0"] - 0.05, 3), "fim": round(max(prox, b[-1]["t1"] + 0.05), 3), "words": b})
    return out


def _montar_narrado(roteiro, mostrar_link, audios):
    """Linha do tempo guiada pela voz: cada cena dura o que o clipe de voz dura (mais uma pausa), e as legendas seguem a fala.
    No modo narrado o cartão mostra só rótulo + texto: o apoio fica no modo sem voz, para o olho não ler o que o ouvido já ouve."""
    from .narracao import falas
    rr = dict(roteiro)
    rr["chamada"] = _chamada_segura(_t(roteiro["chamada"]))
    ft = falas(rr)
    cenas = [c for c in roteiro["cenas"] if _t(c.get("texto"))]
    gancho, chamada = _t(roteiro["gancho"]), _chamada_segura(_t(roteiro["chamada"]))
    hc = audios["hook"]
    hook = max(2.4, round(0.15 + hc["dur"] + 0.4, 2))
    voz, caps, out_beats, t = [{"path": str(hc["path"]), "t0": 0.15}], [], [], hook
    for i, (c, fb, ab) in enumerate(zip(cenas, ft["beats"], audios["beats"])):
        antes, texto = _t(c.get("antes")), _t(c.get("texto"))
        rot = _t(c.get("rotulo")).upper()
        if antes and ab.get("antes"):
            swap = max(1.4, round(0.15 + ab["antes"]["dur"] + 0.45, 2))
            dur = round(swap + 0.1 + ab["texto"]["dur"] + 0.45, 2)
            voz += [{"path": str(ab["antes"]["path"]), "t0": round(t + 0.15, 3)}, {"path": str(ab["texto"]["path"]), "t0": round(t + swap + 0.1, 3)}]
            caps += _blocos(fb["antes"], t + 0.15, ab["antes"]["dur"], ab["antes"]["path"])
            caps += _blocos(fb["texto"], t + swap + 0.1, ab["texto"]["dur"], ab["texto"]["path"])
        else:
            swap, dur = 0.0, max(2.2, round(0.15 + ab["texto"]["dur"] + 0.45, 2))
            voz.append({"path": str(ab["texto"]["path"]), "t0": round(t + 0.15, 3)})
            caps += _blocos(fb["texto"], t + 0.15, ab["texto"]["dur"], ab["texto"]["path"])
        out_beats.append({"t0": round(t, 3), "t1": round(t + dur, 3), "rotulo": rot, "antes": antes, "texto": texto, "apoio": "",
                          "side": -1 if i % 2 == 0 else 1, "react": _reacao(rot, bool(antes)), "swap": swap})
        t += dur
    cc = audios.get("cta")
    cta = max(2.4, round(0.1 + cc["dur"] + 0.7, 2)) if cc else 2.6
    if cc:
        voz.append({"path": str(cc["path"]), "t0": round(t + 0.1, 3)})
        caps += _blocos(ft["cta"], t + 0.1, cc["dur"], cc["path"])
    return {"hook": {"html": _hook_html(gancho, roteiro.get("destaque", "")), "dur": hook}, "beats": out_beats,
            "cta": {"t0": round(t, 3), "t1": round(t + cta, 3), "texto": chamada}, "caps": caps, "total": round(t + cta, 3), "link": bool(mostrar_link),
            "link_label": LINK_LABEL, "voz": voz, "narrado": True}


TEMPLATE = r'''<!doctype html><html><head><meta charset="utf-8"><style>
@font-face{font-family:P;src:url("file://__FONTDIR__/Poppins-Bold.ttf");font-weight:700}
@font-face{font-family:P;src:url("file://__FONTDIR__/Poppins-Medium.ttf");font-weight:500}
html,body{margin:0;background:#0A0E1A;overflow:hidden}
#c{position:absolute;left:0;top:0}
#hl{position:absolute;left:96px;right:96px;top:300px;font-family:P;font-weight:700;font-size:96px;line-height:1.06;letter-spacing:-2px;color:#F5F6FA;text-shadow:0 6px 24px rgba(0,0,0,.35)}
#hl .u{color:#E8A33D}
#bar{position:absolute;left:96px;top:280px;height:10px;width:0;background:#E8A33D;border-radius:5px}
#kar{position:absolute;left:96px;right:96px;top:1270px;text-align:center;font-family:P;font-weight:700;font-size:64px;line-height:1.1;letter-spacing:-1px;color:#F5F6FA;text-shadow:0 6px 22px rgba(0,0,0,.55)}
#link{display:none;opacity:0;position:absolute;left:640px;right:96px;top:1135px;padding:16px 12px;border-radius:44px;background:#E8A33D;color:#0B1E3D;text-align:center;font:700 30px P;box-shadow:0 8px 28px rgba(0,0,0,.35);transform:translateY(10px)}
#ctaCard{display:none;opacity:0;position:absolute;left:150px;right:150px;top:600px;padding:44px 28px 50px;border-radius:40px;background:#fff;text-align:center;font:700 58px/1.12 P;letter-spacing:-1px;color:#0B1E3D;box-shadow:0 18px 48px rgba(0,0,0,.35)}
#ctaCard b{display:block;margin-bottom:20px;font:700 28px P;letter-spacing:3px;color:#E8A33D}
#kar span{display:inline-block;margin:0 12px;opacity:0;transform:translateY(16px)}
#kar span.on{color:#E8A33D}
</style></head><body>
<canvas id="c" width="1080" height="1920"></canvas>
<div id="bar"></div><div id="hl"></div><div id="kar"></div><div id="link">LINK NA BIO</div><div id="ctaCard"></div>
<script>
const W=1080,H=1920,ctx=document.getElementById('c').getContext('2d');
const D=Math.PI/180,clamp=(x,a=0,b=1)=>Math.min(b,Math.max(a,x)),sm=x=>{x=clamp(x);return x*x*(3-2*x)};
const eo=x=>1-Math.pow(1-clamp(x),3),eb=x=>{x=clamp(x);const c1=.2,c3=c1+1;return 1+c3*Math.pow(x-1,3)+c1*Math.pow(x-1,2)};
const LERP=(a,b,k)=>a+(b-a)*k;
const rgb=(c,k=1)=>`rgb(${Math.min(255,c[0]*k)|0},${Math.min(255,c[1]*k)|0},${Math.min(255,c[2]*k)|0})`,mixc=(a,b,k)=>a.map((v,i)=>v+(b[i]-v)*k);
function rng(s){return function(){s|=0;s=s+0x6D2B79F5|0;let t=Math.imul(s^s>>>15,1|s);t=t+Math.imul(t^t>>>7,61|t)^t;return((t^t>>>14)>>>0)/4294967296}}
const add=(a,b)=>[a[0]+b[0],a[1]+b[1],a[2]+b[2]],sub=(a,b)=>[a[0]-b[0],a[1]-b[1],a[2]-b[2]],mul=(a,k)=>[a[0]*k,a[1]*k,a[2]*k],dot=(a,b)=>a[0]*b[0]+a[1]*b[1]+a[2]*b[2];
const cross=(a,b)=>[a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]],nrm=a=>{const l=Math.hypot(...a)||1;return[a[0]/l,a[1]/l,a[2]/l]};
const rx=(v,a)=>{const c=Math.cos(a),s=Math.sin(a);return[v[0],v[1]*c-v[2]*s,v[1]*s+v[2]*c]},ry=(v,a)=>{const c=Math.cos(a),s=Math.sin(a);return[v[0]*c+v[2]*s,v[1],-v[0]*s+v[2]*c]},rz=(v,a)=>{const c=Math.cos(a),s=Math.sin(a);return[v[0]*c-v[1]*s,v[0]*s+v[1]*c,v[2]]};
// ---- câmera (órbita lenta)
const FOV=40*D,F=(H/2)/Math.tan(FOV/2);let CP,CF,CR,CU;const CT=[0,2.6,0];
function camera(t){const a=Math.sin(t*.4)*.16,r=24-1.5*eo(t/1.5);CP=[Math.sin(a)*r,10.5,Math.cos(a)*r];CF=nrm(sub(CT,CP));CR=nrm(cross(CF,[0,1,0]));CU=cross(CR,CF)}
const view=p=>{const d=sub(p,CP);return[dot(d,CR),dot(d,CU),dot(d,CF)]},scr=v=>[W/2+v[0]/v[2]*F,H/2-v[1]/v[2]*F],P2=p=>scr(view(p));
const LUZ=nrm([-.35,.9,.55]);
// ---- caixas
const FACES=[[1,5,7,3],[0,2,6,4],[2,3,7,6],[0,4,5,1],[4,6,7,5],[0,1,3,2]];
let lista=[];
function caixa(c,h,tf,col,direto){const cs=[];for(let i=0;i<8;i++)cs.push(tf([c[0]+(i&1?h[0]:-h[0]),c[1]+(i&2?h[1]:-h[1]),c[2]+(i&4?h[2]:-h[2])]));
  const ctr=tf(c),out=[];
  for(const f of FACES){const pts=f.map(i=>cs[i]);const cen=mul(add(add(pts[0],pts[1]),add(pts[2],pts[3])),.25);const n=nrm(sub(cen,ctr));
    if(dot(n,sub(CP,cen))<=0)continue;out.push({pts,n,z:view(cen)[2],col,sh:.62+.38*Math.max(0,dot(n,LUZ))})}
  if(direto)return out;lista.push(...out);return out}
function decal(quad,n,z,col,extra){lista.push({pts:quad,n,z:z-.06,col,dec:true,...(extra||{})})}
function Tparte(pos,yaw,s,piv,rot){return p=>{let q=p;if(piv){q=add(piv,ry(rz(rx(sub(q,piv),rot[0]),rot[1]),rot[2]||0))}return add(pos,ry(mul(q,s),yaw))}}
const poly=(p,fill,stroke)=>{ctx.fillStyle=fill;ctx.beginPath();ctx.moveTo(...p[0]);for(let i=1;i<p.length;i++)ctx.lineTo(...p[i]);ctx.closePath();ctx.fill();if(stroke){ctx.strokeStyle=stroke;ctx.lineWidth=2;ctx.stroke()}};
// ---- fundo: malha low poly + cristais
const C0=[10,14,26],C1=[11,30,61],C2=[47,111,237],AM=[232,163,61];
const COLS=8,ROWS=14,R=rng(SEED),PM={};for(let j=-1;j<=ROWS+1;j++){PM[j]={};for(let i=-1;i<=COLS+1;i++)PM[j][i]={x:i*W/COLS+(R()-.5)*95,y:j*H/ROWS+(R()-.5)*95,a:R()*6.28,b:R()*6.28}}
const TJ=[];for(let k=0;k<(COLS+3)*(ROWS+3)*2;k++)TJ.push(R());
function fundo(t){ctx.fillStyle=rgb(C0);ctx.fillRect(0,0,W,H);let n=0;
  for(let j=-1;j<=ROWS;j++)for(let i=-1;i<=COLS;i++){const q=(i,j)=>{const p=PM[j][i];return[p.x+Math.sin(t*.7+p.a)*14,p.y+Math.cos(t*.6+p.b)*14]};
    const a=q(i,j),b=q(i+1,j),c=q(i,j+1),d=q(i+1,j+1),tris=((i+j)%2)?[[a,b,d],[a,d,c]]:[[a,b,c],[b,d,c]];
    for(const T of tris){const cy=(T[0][1]+T[1][1]+T[2][1])/3/H;let k=clamp(.1+cy*.8);let col=mixc(mixc(C0,C1,clamp(k*1.7)),C2,Math.max(0,k-.6)*.7);
      col=mixc(col,[255,255,255],(TJ[n]-.5)*.07+(Math.sin(t*1.3+TJ[n]*40)*.5+.5)*.035);ctx.fillStyle=ctx.strokeStyle=rgb(col);ctx.lineWidth=1.2;
      ctx.beginPath();ctx.moveTo(...T[0]);ctx.lineTo(...T[1]);ctx.lineTo(...T[2]);ctx.closePath();ctx.fill();ctx.stroke();n++}}}
// ---- plataforma flutuante
function plataforma(y0,k){const tf=p=>add([0,y0,0],p),fs=caixa([0,-.55,0],[4.3,.55,3.4],tf,[70,110,200],true);
  fs.sort((a,b)=>b.z-a.z);for(const f of fs){const p=f.pts.map(P2);const top=f.n[1]>.5;
    if(top){const g=ctx.createLinearGradient(0,p[0][1],0,p[2][1]);g.addColorStop(0,'#e8edf9');g.addColorStop(1,'#c4d0ee');poly(p,g)}else poly(p,rgb([40,78,168],f.sh*.85),rgb([40,78,168],f.sh*.85))}
  // grade na face de cima
  ctx.strokeStyle='rgba(47,111,237,.22)';ctx.lineWidth=2;
  for(let i=-4;i<=4;i++){ctx.beginPath();const a=P2(tf([i*1.0,0.01,-3.4])),b=P2(tf([i*1.0,0.01,3.4]));ctx.moveTo(...a);ctx.lineTo(...b);ctx.stroke()}
  for(let j=-3;j<=3;j++){ctx.beginPath();const a=P2(tf([-4.3,0.01,j*1.0])),b=P2(tf([4.3,0.01,j*1.0]));ctx.moveTo(...a);ctx.lineTo(...b);ctx.stroke()}
  // faixa âmbar na borda frontal
  const e=[[-4.3,0,3.4],[4.3,0,3.4],[4.3,-.16,3.4],[-4.3,-.16,3.4]].map(v=>P2(tf(v)));poly(e,'#E8A33D');
}
function sombra(x,z,rx_,rz_,a,y=0.02){const pts=[];for(let i=0;i<28;i++){const t=i/28*6.283;pts.push(P2([x+Math.cos(t)*rx_,y,z+Math.sin(t)*rz_]))}
  ctx.fillStyle=`rgba(11,30,61,${a})`;ctx.beginPath();ctx.moveTo(...pts[0]);for(const p of pts)ctx.lineTo(...p);ctx.closePath();ctx.fill()}
// ---- mascote (o mesmo avatar: cubo azul, gravata âmbar, só os olhos)
const AZUL=[47,111,237],AZULc=[62,128,248],AZULp=[24,56,128];
function cubinho(o){const {pos,yaw,s=1,anim}=o,{bobY=0,armL=[0,0],armR=[0,0],legL=0,legR=0,tilt=0,shake=0}=anim;
  const base=(piv,rot)=>Tparte([pos[0],pos[1]+bobY,pos[2]],yaw,s,piv,rot);
  caixa([-.3,.5,0],[.2,.5,.2],base([-.3,1,0],[legL,0]),AZULp);caixa([.3,.5,0],[.2,.5,.2],base([.3,1,0],[legR,0]),AZULp);
  caixa([-.78,1.4,0],[.16,.5,.16],base([-.78,1.9,0],armL),AZUL.map(v=>v*.92));caixa([.78,1.4,0],[.16,.5,.16],base([.78,1.9,0],armR),AZUL.map(v=>v*.92));
  caixa([0,1.35,0],[.58,.62,.42],base(null,null),AZUL);
  const tcab=Tparte([pos[0],pos[1]+bobY,pos[2]],yaw,s,[0,2.1,0],[0,tilt,shake]);caixa([0,2.95,0],[.85,.85,.85],tcab,AZULc);
  const nF=ry([0,0,1],yaw),zc=view(Tparte(pos,yaw,s,null,null)([0,2.95,.85]))[2],vis=dot(nF,sub(CP,add(pos,ry(mul([0,2.95,.85],s),yaw))))>0;
  if(vis){const q=(x0,y0,x1,y1)=>[[x0,y1],[x1,y1],[x1,y0],[x0,y0]].map(p=>tcab([p[0],p[1]+2.95,.86]));
    decal(q(-.5,-.05,-.28,.34),nF,zc,[14,16,28]);decal(q(.28,-.05,.5,.34),nF,zc,[14,16,28]);
    const T=base(null,null);decal([[-.14,1.05],[.14,1.05],[.1,1.9],[-.1,1.9]].map(p=>T([p[0],p[1],.43])),nF,zc+.8,AM)}}
// ---- cartões flutuantes (placa fina com textura)
function cartao(pos,yaw,tilt,sc,tw,th,fn){const tf=p=>add(pos,ry(rz(mul(p,sc),tilt),yaw)),n=ry(rz([0,0,1],tilt),yaw);
  caixa([0,0,0],[1.5,1.9,.07],tf,[245,247,252]);
  const q=[[-1.4,1.8],[1.4,1.8],[-1.4,-1.8]].map(p=>tf([p[0],p[1],.075])),cen=tf([0,0,.08]);
  if(dot(n,sub(CP,cen))>0)decal([q[0],q[1],tf([1.4,-1.8,.075]),q[2]],n,view(cen)[2]-.02,[255,255,255],{q,tex:true,tw,th,fn})}
function desenha(){lista.sort((a,b)=>b.z-a.z);
  for(const f of lista){if(f.tex){const [p0,p1,p2]=f.q.map(P2);ctx.save();ctx.transform((p1[0]-p0[0])/f.tw,(p1[1]-p0[1])/f.tw,(p2[0]-p0[0])/f.th,(p2[1]-p0[1])/f.th,p0[0],p0[1]);f.fn(ctx);ctx.restore();continue}
    const p=f.pts.map(P2);ctx.fillStyle=rgb(f.col,f.dec?1:f.sh);ctx.strokeStyle=ctx.fillStyle;ctx.lineWidth=1.2;ctx.beginPath();ctx.moveTo(...p[0]);for(let i=1;i<4;i++)ctx.lineTo(...p[i]);ctx.closePath();ctx.fill();ctx.stroke()}
  lista=[]}
// ================= guiado por dados =================
const DATA=__DATA__;
const hl=document.getElementById('hl'),bar=document.getElementById('bar'),kar=document.getElementById('kar'),link=document.getElementById('link'),ctaCard=document.getElementById('ctaCard');
hl.innerHTML=DATA.hook.html;
if(DATA.cta.texto){ctaCard.innerHTML='<b>SEGUE COMIGO</b>';ctaCard.appendChild(document.createTextNode(DATA.cta.texto))}
link.textContent=DATA.link_label||'Link na bio.';
(function ajusta(){let fs=96;hl.style.fontSize=fs+'px';while(hl.scrollHeight>372&&fs>56){fs-=4;hl.style.fontSize=fs+'px'}})();
const NEG=['MITO','O ERRO','EVITE','POR QUE ATRAPALHA','ANTES'],POS=['VERDADE','CORRIJA ASSIM','FAÇA ASSIM','FAÇA ISSO','HOJE','NA PRÁTICA','DEPOIS','COMO RESPONDER'];
function tipo(r){r=(r||'').toUpperCase();if(/^\d$/.test(r))return'pos';if(NEG.includes(r))return'neg';if(POS.includes(r))return'pos';return'neu'}
function quebra(c,txt,maxW){const ws=String(txt).split(/\s+/),ls=[];let cur='';for(const w of ws){const t=cur?cur+' '+w:w;if(c.measureText(t).width>maxW&&cur){ls.push(cur);cur=w}else cur=t}if(cur)ls.push(cur);return ls}
function ajustaFonte(c,txt,maxW,maxLinhas,fs0,fsMin,peso){let fs=fs0,ls;do{c.font=`${peso} ${fs}px P`;ls=quebra(c,txt,maxW);if(ls.length<=maxLinhas&&ls.every(l=>c.measureText(l).width<=maxW))break;fs-=2}while(fs>fsMin);return{fs,ls}}
const TW=420,TH=520;
function icone(c,kind,x,y){c.save();c.strokeStyle='#fff';c.fillStyle='#fff';c.lineWidth=11;c.lineCap='round';c.lineJoin='round';
  if(kind==='neg'){c.beginPath();c.moveTo(x-24,y-24);c.lineTo(x+24,y+24);c.moveTo(x+24,y-24);c.lineTo(x-24,y+24);c.stroke()}
  else if(kind==='pos'){c.beginPath();c.moveTo(x-28,y+2);c.lineTo(x-8,y+24);c.lineTo(x+28,y-22);c.stroke()}
  else{c.font='700 62px P';c.textAlign='center';c.fillText('?',x,y+22);c.textAlign='left'}c.restore()}
function desenhaCartao(b,tl){return function(c){
  c.fillStyle='#fff';c.fillRect(0,0,TW,TH);
  let kind=tipo(b.rotulo),head=b.rotulo,body=b.texto,sub=b.apoio,strike=0;
  if(b.antes){ if(tl<b.swap){kind='neg';head='ANTES';body=b.antes;sub='';strike=clamp((tl-(b.swap-.75))/.5)}else{kind='pos';head='DEPOIS'}}
  const col=kind==='neg'?(b.antes?'#7b86a3':'#E5645C'):kind==='pos'?'#2F6FED':'#E8A33D';
  c.fillStyle=col;c.fillRect(0,0,TW,120);
  c.fillStyle='#fff';c.textAlign='left';let hf=/^\d$/.test(head)?84:54;c.font=`700 ${hf}px P`;while(c.measureText(head).width>TW-150&&hf>26){hf-=2;c.font=`700 ${hf}px P`}
  c.fillText(head,30,60+hf*.36);icone(c,kind,TW-62,60);
  const {fs,ls}=ajustaFonte(c,body,TW-60,4,52,34,700);c.font=`700 ${fs}px P`;c.fillStyle='#0B1E3D';
  ls.forEach((s,i)=>c.fillText(s,30,196+i*(fs*1.28)));
  if(strike>0){const y=196+(ls.length-1)*(fs*1.28)/2-fs*.3;c.strokeStyle='#E5645C';c.lineWidth=10;c.lineCap='round';c.beginPath();c.moveTo(24,y);c.lineTo(24+(TW-48)*strike,y);c.stroke()}
  if(sub){c.font='500 32px P';c.fillStyle='#5a6785';const l2=quebra(c,sub,TW-60).slice(0,2);l2.forEach((s,i)=>c.fillText(s,30,196+ls.length*(fs*1.28)+14+i*40))}
  if(!sub){c.fillStyle='#E8A33D';c.fillRect(30,TH-52,150,12)}}}
// legendas (karaokê)
const CAPS=DATA.caps;CAPS.forEach(f=>{f.el=f.words.map(w=>{const e=document.createElement('span');e.textContent=w.w;if(w.hl)e.dataset.hl='1';kar.appendChild(e);return e})});
// reações do mascote por tipo de cena
function reacao(b,t){let u=t-b.t0,R=b.react;const o={armL:[0,0],armR:[0,0],shake:0,tilt:0,jump:0,dip:0};
  if(b.antes){if(u<b.swap){if(u>.3&&u<1.6)o.shake=Math.sin((u-.3)*11)*.4*Math.min(1,(1.6-u)*2);return o}u-=b.swap;R='celebrate'}
  if(R==='no'&&u<1.7){o.shake=Math.sin(u*11)*.45*Math.min(1,(1.7-u)*2)}
  else if(R==='celebrate'&&u>.25&&u<2.4){const kk=Math.min(1,(u-.25)*3);o.armL=[-3.1*kk,.95*kk];o.armR=[-3.1*kk,-.95*kk];o.jump=Math.abs(Math.sin((u-.25)*4.2))*.9}
  else if(R==='point'&&u>.2&&u<2.2){const kk=Math.min(1,(u-.2)*3);if(b.side<0)o.armL=[-3.1*kk,.95*kk];else o.armR=[-3.1*kk,-.95*kk]}
  else if(R==='think'&&u>.2&&u<2.4){const kk=sm((u-.2)/.4);o.tilt=.22*kk;o.armR=[-1.7*kk,-.15*kk]}
  else if(u<1.0){o.dip=-.1*Math.abs(Math.sin(u*8))}
  return o}
function render(t){camera(t);ctx.clearRect(0,0,W,H);fundo(t);
  const k=eb((t-.1)/.9),y0=LERP(-9,0,k)+Math.sin(t*1.4)*.12;plataforma(y0,k);
  const entra=clamp((t-.25)/.75),px=LERP(-3.4,0,sm(entra)),hop=(entra>0&&entra<1)?Math.sin(entra*Math.PI)*.12:0,walk=(entra>0&&entra<1)?Math.sin((t-.25)*16)*.25:0;
  let r={armL:[0,0],armR:[0,0],shake:0,tilt:0,jump:0,dip:0};
  const B=DATA.beats;let cur=null;for(const b of B)if(t>=b.t0&&t<b.t1)cur=b;
  if(cur)r=reacao(cur,t);
  if(t>=DATA.cta.t0){const u=t-DATA.cta.t0,kk=Math.min(1,u*3);r.armL=[-3.1*kk,.95*kk];r.armR=[-3.1*kk,-.95*kk];r.jump=Math.abs(Math.sin(u*4.2))*.7}
  const mp=[px,y0+hop+r.jump,.9];sombra(mp[0],mp[2],1.3,.95,.32-(hop+r.jump)*.08,y0+.02);
  // cartões: no máximo 2 ao mesmo tempo, alternando esquerda e direita
  B.forEach((b,i)=>{if(t<b.t0)return;const sai=sm((t-b.t1)/.25);if(sai>=1)return;
    const kb=eb((t-b.t0)/.6),x=b.side*2.95;
    cartao([LERP(x,b.side*12,sai),LERP(14,4.9,kb)+Math.sin(t*2+i)*.15,-.6],-b.side*.5,-b.side*.08,.95,TW,TH,desenhaCartao(b,t-b.t0))});
  cubinho({pos:mp,yaw:.15,s:1.12,anim:{bobY:Math.sin(t*3.2)*.05+r.dip,armL:r.armL,armR:r.armR,legL:walk,legR:-walk,tilt:r.tilt,shake:r.shake}});
  desenha();
  const g=ctx.createRadialGradient(W/2,H*.5,H*.3,W/2,H*.5,H*.78);g.addColorStop(0,'rgba(0,0,0,0)');g.addColorStop(1,'rgba(2,6,20,.4)');ctx.fillStyle=g;ctx.fillRect(0,0,W,H);
  const kt=eo(t/.4),hs=1-sm((t-(DATA.hook.dur-.35))/.35);hl.style.opacity=kt*hs;hl.style.transform=`translateY(${(1-kt)*30-(1-hs)*40}px)`;
  bar.style.width=(300*eo((t-.3)/.5))+'px';bar.style.opacity=hs;
  const ck=eo((t-DATA.cta.t0)/.35),cs=1-eo((t-(DATA.cta.t1-.3))/.3),ctaVis=!!DATA.cta.texto&&t>=DATA.cta.t0&&t<DATA.cta.t1;
  ctaCard.style.display=ctaVis?'block':'none';ctaCard.style.opacity=ctaVis?ck*cs:0;ctaCard.style.transform=`translateY(${(1-ck)*18-(1-cs)*18}px)`;
  const linkK=eo((t-DATA.cta.t0-.5)/.35);link.style.display=DATA.link&&t>=DATA.cta.t0+.5?'block':'none';link.style.opacity=linkK;link.style.transform=`translateY(${(1-linkK)*10}px)`;
  CAPS.forEach(f=>{const vis=t>=f.ini&&t<f.fim;f.el.forEach((e,i)=>{const w=f.words[i],on=vis&&t>=w.t0,k3=eo((t-w.t0)/.18),falando=on&&t<w.t1;e.style.display=vis?'inline-block':'none';
    e.style.opacity=on?1:0;e.style.transform=`translateY(${on?(1-k3)*16:16}px) scale(${falando?1.08:1})`;e.style.color=(falando||e.dataset.hl)?'#E8A33D':'#F5F6FA'})});
}
</script></body></html>
'''


def _render_cena(nome, arquivo: Path, workdir: Path, capa: Path = None, mostrar_link: bool = False, audios=None, roteiro=None):
    """Renderiza uma cena standalone enviada como arquivo HTML (ex.: as que o Claude entregou) e devolve
    (frames, duracao, dados da cena). A timeline da cena vem dela mesma (window.DURATION / window.seek)."""
    html = Path(arquivo).read_text(encoding="utf-8")
    workdir = Path(workdir).resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    f = workdir / "cena.html"
    f.write_text(html, encoding="utf-8")
    frames = []
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--allow-file-access-from-files"])
        pg = browser.new_page(viewport={"width": 1080, "height": 1920})
        erros = []
        pg.on("pageerror", lambda e: erros.append(str(e)[:200]))
        fala = {}
        if roteiro:
            from .narracao import falas, _limpo, _ponto
            nar = falas(roteiro) or {}
            beats = nar.get("beats") or []
            cta = nar.get("cta") or ""
            gancho = nar.get("hook") or _limpo(roteiro.get("gancho"))
            cenas = roteiro.get("cenas") or []
            def fb(i):
                b = beats[i] if i < len(beats) else {}
                return b.get("texto") or (_ponto(cenas[i].get("texto")) if i < len(cenas) else "")
            if nome == "cena_quadro_fluxo":
                etapas = []
                for i, c in enumerate(cenas):
                    if not c.get("texto"):
                        continue
                    etapas.append({"texto": _limpo(c.get("texto")), "fala": fb(i)})
                fala = {"titulo": gancho, "etapas": etapas, "fecho": cta}
            elif nome.startswith("cena_passos"):
                passos = []
                for i, c in enumerate(cenas):
                    if not c.get("texto"):
                        continue
                    passos.append({"rotulo": _limpo(c.get("rotulo")) or f"PASSO {i + 1}", "texto": _limpo(c.get("texto")), "fala": fb(i)})
                fala = {"titulo": gancho, "passos": passos, "fecho": cta}
            elif nome == "cena_quadro_checklist":
                itens = []
                for i, c in enumerate(cenas):
                    if not c.get("texto"):
                        continue
                    itens.append({"texto": _limpo(c.get("texto")), "fala": fb(i)})
                fala = {"titulo": gancho, "itens": itens, "fecho": cta}
            elif nome == "cena_pergunta_mascote":
                fala = {"titulo": gancho, "pergunta": gancho, "falaPergunta": fb(0) if beats else gancho,
                        "resposta": fb(1) if len(beats) > 1 else cta, "falaResposta": fb(1) if len(beats) > 1 else cta,
                        "fecho": cta if len(beats) > 1 else ""}
        if fala:
            pg.add_init_script(f"window.REEL_FALA = {json.dumps(fala)};")
        pg.goto(f"file://{f}")
        pg.wait_for_timeout(500)
        if erros:
            browser.close()
            raise RuntimeError("erro no cenário da cena: " + erros[0])
        dur = float(pg.evaluate("window.DURATION") or 20.0)
        n = int(round((dur + 0.4) * FPS))
        if capa:
            try:
                pg.evaluate(f"window.seek({max(1.0, dur - 0.6):.3f})")
                Path(capa).parent.mkdir(parents=True, exist_ok=True)
                pg.screenshot(path=str(capa))
            except Exception as e:
                print(f"[reel-palco] não consegui gerar a capa: {e}", flush=True)
        for i in range(n):
            pg.evaluate(f"window.seek({i / FPS:.4f})")
            fp = workdir / f"q{i:04d}.jpg"
            pg.screenshot(path=str(fp), type="jpeg", quality=90)
            frames.append((fp, 1 / FPS))
        if erros:
            browser.close()
            raise RuntimeError("erro no cenário da cena: " + erros[0])
        cronas = []
        try:
            # Ler a timeline com o navegador ainda aberto: depois do browser.close() o Playwright já foi
            # encerrado e o evaluate falha ("Event loop is closed"), deixando o Reel sem narração.
            cronas = pg.evaluate("window.CRONAS") or []
        except Exception as e:
            print(f"[reel-palco] nao consegui ler a linha do tempo da cena ({str(e)[:120]}); o Reel vai sair sem narracao", flush=True)
        browser.close()
    f.unlink(missing_ok=True)
    print(f"[reel-palco] cena {nome}: {len(frames)} quadros, {dur:.0f}s de vídeo", flush=True)
    cronas = [c for c in (cronas or []) if c.get("texto")]
    return frames, dur, {"voz": None, "total": dur, "beats": [], "cronas": cronas}


def render_reel_palco(roteiro, formato, workdir: Path, capa: Path = None, mostrar_link: bool = False, audios=None, animacao: str = "plano"):
    """Renderiza o Reel e devolve ([(quadro, segundos)], segundos totais, dados da cena).
    `animacao` escolhe qual variante do palco renderizar; sem ela, sorteia do pool."""
    roteiro = limpar_campos_formato(roteiro, formato)
    if animacao == "cena_passos_mascote":
        return _render_cena("cena_passos_mascote", Path(ASSETS) / "reel_cena_passos_mascote.html", workdir, capa, mostrar_link, audios, roteiro)
    if animacao == "cena_pergunta_mascote":
        return _render_cena("cena_pergunta_mascote", Path(ASSETS) / "reel_cena_pergunta_mascote.html", workdir, capa, mostrar_link, audios, roteiro)
    if animacao == "cena_quadro_checklist":
        return _render_cena("cena_quadro_checklist", Path(ASSETS) / "reel_cena_quadro_checklist.html", workdir, capa, mostrar_link, audios, roteiro)
    if animacao == "cena_quadro_fluxo":
        return _render_cena("cena_quadro_fluxo", Path(ASSETS) / "reel_cena_quadro_fluxo.html", workdir, capa, mostrar_link, audios, roteiro)
    if animacao and animacao != "plano":
        print(f"[reel-palco] animacao '{animacao}' ainda nao implementada; usando a 'plano'", flush=True)
        animacao = "plano"
    dados = montar_dados(roteiro, mostrar_link, audios)
    seed = int(hashlib.sha1(clean(roteiro["gancho"]).encode()).hexdigest()[:6], 16) % 997 + 3
    pagina = (TEMPLATE.replace("__FONTDIR__", str(ASSETS)).replace("SEED", str(seed))
              .replace("__DATA__", json.dumps({k: v for k, v in dados.items() if k != "voz"}, ensure_ascii=False)))
    workdir = Path(workdir).resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    f = workdir / "palco.html"
    f.write_text(pagina, encoding="utf-8")
    n = int(round((dados["total"] + 0.4) * FPS))
    frames = []
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--allow-file-access-from-files"])
        pg = browser.new_page(viewport={"width": 1080, "height": 1920})
        erros = []
        pg.on("pageerror", lambda e: erros.append(str(e)[:200]))
        pg.goto(f"file://{f}")
        pg.wait_for_timeout(500)
        if erros:
            browser.close()
            raise RuntimeError("erro no cenário do Reel: " + erros[0])
        if capa:   # capa = título e mascote já no palco, antes dos cartões
            try:
                pg.evaluate(f"render({max(1.0, dados['hook']['dur'] - 0.6):.3f})")
                Path(capa).parent.mkdir(parents=True, exist_ok=True)
                pg.screenshot(path=str(capa))
            except Exception as e:
                print(f"[reel-palco] não consegui gerar a capa: {e}", flush=True)
        for i in range(n):
            pg.evaluate(f"render({i / FPS:.4f})")
            fp = workdir / f"q{i:04d}.jpg"
            pg.screenshot(path=str(fp), type="jpeg", quality=90)
            frames.append((fp, 1 / FPS))
        if erros:
            browser.close()
            raise RuntimeError("erro no cenário do Reel: " + erros[0])
        browser.close()
    f.unlink(missing_ok=True)
    print(f"[reel-palco] {len(dados['beats'])} cartões, {dados['total']:.0f}s de vídeo ({n} quadros, formato {formato}" + (", narrado" if audios else "") + ")", flush=True)
    return frames, dados["total"], dados
