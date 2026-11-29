"""
O atalho de desenho contra o motor exato da fila de pixels.

A PPU tem dois caminhos para desenhar uma linha (ver `PPU._iniciar_modo3`): o
MOTOR de `gb/fifo.py`, que imita o hardware dot a dot e é o que passa nas ROMs
da Mealybug, e o ATALHO, que desenha tile a tile e é umas dez vezes mais
rápido. O emulador só é confiável se os dois derem SEMPRE a mesma resposta nas
linhas em que o atalho é usado.

"Sempre" não se prova com meia dúzia de casos escolhidos à mão — quem escolhe os
casos tende a escolher os que já sabe que funcionam. Por isso este teste sorteia:
memória de vídeo, sprites, rolagem, janela, paletas e bits do LCDC aleatórios,
milhares de linhas, e compara pixel a pixel, mais a duração do modo 3 e o
contador de linhas da janela. A semente é fixa, para que uma falha seja
reproduzível.

Foi este teste que encontrou, ao ser escrito, uma diferença sutil de prioridade:
quando o sprite que vence um pixel está "atrás do fundo", o hardware mostra o
FUNDO, mesmo que haja outro sprite por baixo. O desenhista antigo mostrava o
sprite de baixo.

    python tests/test_fifo.py            os sorteios padrão
    python tests/test_fifo.py 20000      mais sorteios
"""

import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from harness import Suite, maquina_de_teste     # noqa: E402
from gb.fifo import Linha, sprites_da_linha     # noqa: E402
from gb.ppu import LARGURA                      # noqa: E402

s = Suite("Atalho de desenho x motor exato")


def sortear_cena(m, rng):
    """Enche a memória de vídeo e os registradores de lixo plausível."""
    p = m.ppu
    for i in range(0x1800):
        p.vram[i] = rng.randrange(256) if rng.random() < 0.7 else 0
    for i in range(0x1800, 0x2000):
        p.vram[i] = rng.randrange(256)
    ly = rng.randrange(144)
    for i in range(40):
        perto = rng.random() < 0.5
        p.oam[i * 4] = (ly + 16 - rng.randrange(16)) & 0xFF if perto else rng.randrange(256)
        p.oam[i * 4 + 1] = rng.randrange(176)
        p.oam[i * 4 + 2] = rng.randrange(256)
        p.oam[i * 4 + 3] = rng.randrange(256)
    p.lcdc = 0x80 | rng.randrange(128)
    p.scx = rng.randrange(256)
    p.scy = rng.randrange(256)
    p.bgp = rng.randrange(256)
    p.obp0 = rng.randrange(256)
    p.obp1 = rng.randrange(256)
    p.wx = rng.choice((rng.randrange(256), rng.randrange(7, 167), 7, 166, 167,
                       rng.randrange(11)))
    p.wy = rng.randrange(256)
    p.ly = ly
    p.janela_no_quadro = rng.random() < 0.5
    p.wly = rng.randrange(256)
    p.renderizar = True
    # A varredura arma a janela quando o LY chega ao WY, antes do modo 3.
    p._janela_armar()
    # A OAM foi escrita por fora do barramento: a PPU precisa ser avisada.
    p.oam_mudou = True


def pelo_motor(m):
    """A linha desenhada inteira pelo motor exato."""
    p = m.ppu
    p.regs_modo3 = (p.lcdc, p.scx, p.scy, p.bgp, p.obp0, p.obp1, p.wx, p.wy,
                    p.janela_no_quadro, p.wly)
    sprites = sprites_da_linha(p.oam, p.ly, p.lcdc & 0x04)
    fb = bytearray(len(p.framebuffer))
    linha = Linha(p, sprites, [], fb, p.ly * LARGURA)
    fim = linha.rodar()
    base = p.ly * LARGURA
    return bytes(fb[base:base + LARGURA]), fim, linha.wly


def pelo_caminho_normal(m):
    """A linha como a PPU a desenha de verdade — pelo atalho, quando pode."""
    p = m.ppu
    p.linha0_ao_ligar = False
    p._iniciar_modo3()
    base = p.ly * LARGURA
    return bytes(p.framebuffer[base:base + LARGURA]), p.dot_hblank, p.wly


def teste_atalho_igual_ao_motor(sorteios=1500):
    rng = random.Random(1989)
    m = maquina_de_teste()
    pelo_atalho = 0
    divergencias = []
    for n in range(sorteios):
        sortear_cena(m, rng)
        p = m.ppu
        estado = (p.janela_no_quadro, p.wly)
        esperado = pelo_motor(m)
        p.janela_no_quadro, p.wly = estado

        motor_antes = getattr(p, "_vezes_motor", 0)
        original = p._rodar_linha

        def contar():
            p._vezes_motor = getattr(p, "_vezes_motor", 0) + 1
            original()
        p._rodar_linha = contar
        obtido = pelo_caminho_normal(m)
        p._rodar_linha = original
        if getattr(p, "_vezes_motor", 0) == motor_antes:
            pelo_atalho += 1

        if obtido != esperado and len(divergencias) < 5:
            divergencias.append(
                f"sorteio {n}: lcdc={p.lcdc:02X} scx={p.scx} wx={p.wx} "
                f"armada={estado[0]} ly={p.ly} — duração {obtido[1]} x {esperado[1]}, "
                f"wly {obtido[2]} x {esperado[2]}, pixels "
                f"{'iguais' if obtido[0] == esperado[0] else 'diferentes'}")
    s.checar(not divergencias,
             f"{sorteios} linhas sorteadas: o atalho dá a mesma imagem, duração "
             f"e contador da janela que o motor",
             "; ".join(divergencias))
    s.checar(pelo_atalho > sorteios * 0.6,
             "a maioria das linhas sorteadas passa mesmo pelo atalho",
             f"só {pelo_atalho} de {sorteios}")


if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 1500
    teste_atalho_igual_ao_motor(n)
    sys.exit(0 if s.relatorio() else 1)
