"""
A PPU — o chip que desenha a tela.

Uma placa de vídeo moderna recebe uma imagem pronta e a mostra. A PPU do Game
Boy não tem memória para isso: uma tela de 160x144 com 2 bits por pixel ocuparia
5.760 bytes, e o console inteiro tem 8.192 de memória de trabalho. Guardar a
imagem seria gastar quase tudo com uma coisa só.

A saída é não guardar imagem nenhuma. A PPU monta a tela LINHA POR LINHA, na
hora, e cada linha é jogada fora assim que passa. O que fica guardado é a
receita: um catálogo de desenhos de 8x8 e um mapa dizendo onde cada um vai.


TILES: O CATÁLOGO DE DESENHOS
-----------------------------

Um tile é um quadradinho de 8x8 pixels, e cada pixel tem 4 valores possíveis —
os quatro tons do console. Dois bits por pixel, 64 pixels, 16 bytes por tile.

O formato de armazenamento é o que confunde de primeira. Os dois bits de um
pixel NÃO ficam juntos: o tile é guardado como dois "planos" entrelaçados, dois
bytes por linha. O primeiro byte tem o bit de baixo dos oito pixels; o segundo,
o bit de cima.

    byte 0:  0 1 1 1 1 1 1 0     ← bits de baixo dos 8 pixels
    byte 1:  0 0 1 1 1 1 0 0     ← bits de cima
             ─────────────────
    pixel:   0 1 3 3 3 3 1 0     ← a cor de cada um, montada dos dois

Parece complicação gratuita e não é: assim o chip lê os dois bytes de uma vez e
extrai os oito pixels em paralelo, um bit de cada byte por vez.

A tabela `TILE`, em `fifo.py`, faz essa desmontagem, e o resultado fica em cache
porque os mesmos tiles reaparecem o tempo todo.


O MAPA: ONDE CADA TILE VAI
--------------------------

O fundo é uma grade de 32x32 tiles — 256x256 pixels, bem maior que a tela. Cada
posição do mapa guarda um byte: o número do tile que vai ali.

A tela mostra uma JANELA de 160x144 dentro dessa grade, e os registradores SCX e
SCY dizem onde essa janela está. Mudar SCX de 1 em 1 rola o cenário suavemente,
sem redesenhar nada — a memória continua igual, só o recorte se move. É assim
que praticamente todo jogo de plataforma do console rola a tela.

A grade dá a volta: passar do fim volta ao começo, o que faz um cenário
repetitivo rolar para sempre com 1 KB de mapa.


SPRITES: O QUE SE MEXE POR CIMA
-------------------------------

Personagens e objetos não fazem parte do mapa — se fizessem, movê-los exigiria
reescrever o cenário toda vez. Eles são sprites: até 40 desenhos com posição
própria, listados numa tabela de 160 bytes chamada OAM, quatro bytes cada.

    byte 0   posição Y (com 16 somados)
    byte 1   posição X (com 8 somados)
    byte 2   número do tile
    byte 3   atributos: paleta, espelhamento, prioridade

Os deslocamentos de 16 e 8 existem para permitir que um sprite entre em cena
pela borda: com Y=0 ele está totalmente escondido acima da tela.

E há um limite que se vê jogando: a PPU só consegue desenhar 10 sprites por
linha. O décimo primeiro simplesmente não aparece. É por isso que jogos antigos
piscam personagens quando há gente demais na mesma altura da tela — não é bug do
jogo, é o hardware chegando ao limite.


OS MODOS, E POR QUE A CPU FICA DE FORA
--------------------------------------

Cada linha da tela dura exatamente 456 dots — e um dot é um T-cycle. A PPU passa
por três fases:

    Modo 2   80 dots      procura quais sprites aparecem nesta linha
    Modo 3   172+ dots    desenha os pixels de verdade
    Modo 0   o que sobrar descanso até a linha seguinte (H-Blank)

Durante os modos 2 e 3 a PPU está usando a memória de vídeo, e a CPU é
BLOQUEADA: qualquer leitura devolve 0xFF e qualquer escrita é descartada. Não é
proteção de software, é disputa física pelo mesmo barramento.

Depois das 144 linhas visíveis vêm 10 linhas de Modo 1, o V-Blank — herança da
TV de tubo, que precisava desse tempo para levar o feixe de volta ao topo. Como
não há nada a desenhar, a memória de vídeo fica livre, e é nessa janela que todo
jogo faz suas atualizações gráficas.

    154 linhas x 456 dots = 70.224 dots por quadro ≈ 59,7 quadros por segundo
"""


from .fifo import Linha, sprites_da_linha, TILE, TILE_ESPELHADO, TRADUCAO

# Linhas de tile com a paleta JÁ aplicada, prontas para copiar no framebuffer.
# A chave junta paleta e padrão num único inteiro: usar uma tupla como chave
# alocaria um objeto por consulta, que é justamente o que este cache evita.
#
# Ele nasceu de um problema medido, não de suposição. Sem ele, cada tile
# desenhado alocava dois objetos: a fatia da linha e o resultado do
# `translate()`. São vinte tiles por linha, 144 linhas por quadro, 60 quadros
# por segundo — mais de trezentos mil objetos por segundo indo para o coletor de
# lixo, que os devolvia na forma de engasgos no meio do jogo.
_CACHE_TRADUZIDA = {}
_LIMITE_DO_CACHE = 1 << 16


def linha_traduzida(chave, paleta):
    """Os 8 pixels de um tile, desmontados e paletizados."""
    k = (paleta << 16) | chave
    linha = _CACHE_TRADUZIDA.get(k)
    if linha is None:
        if len(_CACHE_TRADUZIDA) > _LIMITE_DO_CACHE:
            _CACHE_TRADUZIDA.clear()
        linha = TILE[chave].translate(TRADUCAO[paleta])
        _CACHE_TRADUZIDA[k] = linha
    return linha


# AS LINHAS DE TILE JÁ DESMONTADAS
# ---------------------------------
#
# A VRAM guarda 384 tiles de 8 linhas cada, e cada linha são 2 bytes que só
# viram 8 índices de cor depois de "desmontados" (ver `fifo._desmontar`). O
# fundo de uma linha da tela precisa de 21 dessas linhas de tile, e desmontá-las
# uma a uma, num laço em Python, era o trecho mais caro do quadro depois da CPU.
#
# Só que os tiles mudam pouco: um jogo escreve na VRAM algumas dezenas de bytes
# por quadro e lê milhares. Então cada uma das 3072 linhas de tile fica guardada
# já desmontada, numa lista, e a linha da tela vira uma colagem: pegar os 32
# índices do mapa, achar a linha de tile de cada um e juntar tudo — operações
# que, encadeadas com `map` e `bytes.join`, rodam inteiras em C.
#
# A lista é posição `tile * 8 + linha`. Os índices do mapa viram posições por
# uma das tabelas abaixo, uma para cada linha do tile e cada esquema de
# endereçamento. No esquema 0x8000 o índice é o próprio tile; no 0x8800 ele tem
# sinal e conta a partir do tile 256, então 0-127 são os tiles 256-383 e
# 128-255 são os tiles 128-255.
_POSICAO_8000 = tuple([n * 8 + y for n in range(256)] for y in range(8))
_POSICAO_8800 = tuple([(n + 256 if n < 128 else n) * 8 + y for n in range(256)]
                      for y in range(8))


# Em que dot a busca de sprites está em cada fileira da OAM, para o bug de
# corrupção. A busca lê uma entrada a cada 2 dots, começando 4 dots antes do
# início da linha; uma fileira são 2 entradas. Calibrado contra as ROMs
# `oam_bug` da Blargg. Ver `_fileira_varrida`.
DESLOC_OAM_BUG = 4

# A duração do modo 3 por configuração da linha. Ver `PPU._duracao`.
_DURACAO = {}

# Com a janela começando antes do pixel 7 (WX < 7), a imagem depende de
# detalhes da fila de pixels que o atalho não reproduz: essas linhas vão para o
# motor. O limite foi achado pelo teste diferencial de `tests/test_fifo.py` — o
# atalho erra a partir de WX = 5 — e tem uma folga de segurança.
LIMITE_WX = 7

LARGURA = 160
ALTURA = 144

DOTS_POR_LINHA = 456
LINHAS_TOTAIS = 154          # 144 visíveis + 10 de V-Blank
DOTS_MODO2 = 80               # a busca de sprites: dots 0 a 79

# Onde a varredura está quando a ROM de boot entrega o controle ao jogo: na
# última linha do V-Blank (a 153, que já lê LY = 0), no dot 395. É o estado que
# o DocBoy usa ao pular a ROM de boot, medido contra hardware.
LINHA_POS_BOOT = 153
DOT_POS_BOOT = 394

# Em que dot a varredura recomeça quando o vídeo é ligado. Ver `PPU._ligar`.
DOTS_AO_LIGAR = 2

# Quantos dots antes da LEITURA acontece uma ESCRITA da CPU.
#
# Dentro de um M-cycle, a CPU lê no último dos 4 dots e escreve no segundo. O
# `tick4` avança o vídeo os 4 dots e só então a CPU age — o que está certo para
# a leitura, mas faz a escrita enxergar 2 dots de futuro. Toda escrita que
# depende do instante (registradores no meio do desenho, travas de VRAM e OAM,
# STAT, LYC) é tratada como tendo acontecido 2 dots antes.
# [mooneye/lcdon_write_timing]
FASE_ESCRITA = 2

IRQ_VBLANK = 0x01
IRQ_STAT = 0x02

# Quantos dots depois da borda o pedido de interrupção do STAT fica visível.
ATRASO_IRQ_STAT = 2

# Os quatro tons da DMG em RGB, do mais claro para o mais escuro. O verde não é
# licença poética: a tela original era um LCD sobre fundo verde-oliva.
PALETA_DMG = (0xE0F8D0, 0x88C070, 0x346856, 0x081820)

# Os momentos de uma linha em que algo muda. Cada número é o dot DEPOIS do qual
# a mudança vale — a PPU os alcança comparando com o seu contador de dots.
#
# A linha "começa" no dot 0, mas a passagem de uma linha à outra é espalhada
# pelos últimos dots da anterior: o LY muda no 453, o modo 2 aparece no STAT no
# 454, e a interrupção do modo 2 sai já no 452. Ver `_processar_evento`.
E_MODO3 = 3              # dot 78: o STAT mostra o modo 3; o desenho começa
E_PIXELS = 4             # dot 79: idem, na primeira linha depois de ligar
E_HBLANK = 5             # fim do modo 3 (varia)
E_HBLANK_L0_A = 6        # primeira linha depois de ligar: libera os barramentos
E_HBLANK_L0_B = 7        # ... e só então mostra o modo 0
E_IRQ_OAM = 8            # dot 452: a interrupção do modo 2 da próxima linha
E_LY = 9                 # dot 453: o LY avança
E_LYC = 10               # dot 454: a comparação LY=LYC volta; modo 2 no STAT
E_LINHA = 11             # dot 455: a linha acabou
E_153_LY0 = 12           # linha 153, dot 1: o LY já lê 0
E_153_LYC_OFF = 13       # linha 153, dot 2
E_153_LYC_ON = 14        # linha 153, dot 6
E_153_FIM = 15           # linha 153, dot 453: prepara o quadro seguinte
E_QUADRO = 16            # linha 153, dot 455: começa o quadro seguinte

# O dot de cada evento fixo. O E_HBLANK é calculado linha a linha.
DOT_DO_EVENTO = {
    E_MODO3: 78, E_PIXELS: 79,
    E_IRQ_OAM: 452, E_LY: 453, E_LYC: 454, E_LINHA: 455,
    E_153_LY0: 1, E_153_LYC_OFF: 2, E_153_LYC_ON: 6, E_153_FIM: 453,
    E_QUADRO: 455,
}

# O mesmo, já como o dot a partir do qual o evento vale (o dot seguinte).
_LIMITE_FIXO = {ev: d + 1 for ev, d in DOT_DO_EVENTO.items()}

# Os registradores de vídeo cuja escrita no meio do modo 3 muda a imagem.
REGS_DO_DESENHO = frozenset((0xFF40, 0xFF42, 0xFF43, 0xFF47, 0xFF48, 0xFF49,
                             0xFF4A, 0xFF4B))

SEM_EVENTO = 1 << 30


class PPU:
    def __init__(self, bus):
        self.bus = bus

        self.vram = bytearray(0x2000)   # 8 KB: os tiles e os dois mapas
        self.oam = bytearray(0xA0)      # 160 bytes: a tabela dos 40 sprites

        # --- Registradores, todos em FF40-FF4B ---
        self.lcdc = 0x91     # o painel de controle: liga/desliga cada camada
        self.stat = 0x00     # os 4 bits de "quais eventos interrompem" (3-6)
        self.scy = 0         # rolagem vertical do fundo
        self.scx = 0         # rolagem horizontal do fundo
        self.ly = 0          # linha sendo desenhada agora (0 a 153)
        self.lyc = 0         # linha em que o jogo quer ser avisado
        self.bgp = 0xFC      # paleta do fundo
        self.obp0 = 0xFF     # paleta 0 dos sprites
        self.obp1 = 0xFF     # paleta 1 dos sprites
        self.wy = 0          # posição vertical da janela
        self.wx = 0          # posição horizontal da janela (com 7 somados)

        # --- A varredura ---
        # `dot` conta quantos dots desta linha já passaram (0 a 455). O resto
        # do console só olha para ele através dos eventos.
        self.dot = 0
        # Há DOIS modos, e quase sempre são iguais. `modo` é o que o jogo lê no
        # STAT; `modo_int` é o que a PPU está fazendo de fato, e é o que decide
        # as interrupções. Eles divergem em três situações curtas, todas
        # medidas em hardware: a primeira linha depois de ligar o vídeo, o fim
        # do V-Blank e a duração de um DMA.
        self.modo = 2
        self.modo_int = 2

        # O próximo evento da linha, e o dot em que ele acontece. O `tick4` da
        # máquina compara só o segundo — ver `step`.
        self.evento = E_MODO3
        self.lim = DOT_DO_EVENTO[E_MODO3] + 1
        self.proximo_evento = self.lim
        self.dot_hblank = 251
        # Uma interrupção de STAT que já foi decidida mas sai 1 dot depois, e o
        # dot "de agora" para quem decide — o do evento, ou o de uma escrita.
        self.irq_em = SEM_EVENTO
        self.agora = 0
        # Pedidos de interrupção que a CPU em HALT só verá no M-cycle seguinte.
        self.adiado = 0
        self.adiado_em = SEM_EVENTO

        # Os dois barramentos de vídeo, do ponto de vista da CPU. As trocas
        # recentes ficam guardadas, porque uma escrita da CPU enxerga o estado
        # de 2 dots atrás (ver FASE_ESCRITA).
        self.vram_travada = False
        self.oam_travada = True
        self.hist_vram = []
        self.hist_oam = []
        # A tabela linha -> sprites, refeita quando a OAM muda.
        self.oam_mudou = True
        self._tab_alto = -1
        self._tab_sprites = None

        # A comparação LY = LYC. Ela usa a sua própria cópia do LY (`ly_cmp`),
        # porque na linha 153 o LY vira 0 alguns dots antes de a comparação
        # perceber, e fica DESLIGADA por alguns dots em cada troca de linha.
        self.ly_cmp = 0
        self.lyc_ligada = True

        # O estado do sinal combinado de interrupção do STAT no dot anterior.
        # Guardar isso é o que implementa o "STAT blocking" — ver `_atualizar_stat`.
        self.linha_stat = False
        # O bit LY=LYC do STAT congela quando o vídeo é desligado.
        self.lyc_flag = False

        # A primeira linha depois de ligar o vídeo é diferente das outras.
        self.linha0_ao_ligar = False

        # --- A janela ---
        # `janela_no_quadro` fica verdadeiro, até o fim do quadro, assim que em
        # algum dot a janela estiver ligada com LY == WY. Só depois disso ela
        # pode aparecer — o WY não é conferido de novo.
        self.janela_no_quadro = False
        # O contador de linhas da janela. Começa em 255 a cada quadro e anda a
        # cada vez que a janela dispara; o primeiro disparo o leva a 0.
        self.wly = 0xFF

        # --- O modo 3 da linha atual ---
        self.em_modo3 = False
        self.regs_modo3 = None
        self.sprites_modo3 = None
        self.escritas_modo3 = []

        self.ligado = True
        self.frame_pronto = False

        # Quando False, a PPU emula tudo normalmente mas não gasta tempo
        # pintando pixels. Serve para pular quadros de VÍDEO sem alterar nada da
        # emulação — o frontend usa isso quando a máquina não acompanha.
        self.renderizar = True

        # A imagem sendo montada: um byte por pixel, com o índice de cor já
        # paletizado. Quem converte para RGB é o frontend.
        self.framebuffer = bytearray(LARGURA * ALTURA)

        # Os índices de cor do fundo ANTES da paleta, só da linha atual. São
        # necessários para a prioridade dos sprites, que compara com "cor 0" —
        # e a cor 0 depois da paleta pode ser qualquer tom.
        self._cor_bg_linha = bytearray(LARGURA)

        # As 3072 linhas de tile desmontadas, e a cópia da área de tiles da VRAM
        # que elas refletem. Ver `_linhas_de_tile`.
        self._linhas_tile = [bytes(8)] * 3072
        self._tiles_vistos = bytes(0x1800)

    # ==================================================================
    # Passagem do tempo
    # ==================================================================
    def step(self):
        """
        Avança 4 dots (1 M-cycle).

        Roda mais de um milhão de vezes por segundo emulado, então o caminho
        comum precisa ser muito barato: uma soma e uma comparação. Toda a lógica
        pesada — trocar de modo, avaliar interrupções, desenhar — só acontece
        quando o dot alcança o evento previsto.

        Este método tem uma cópia inline dentro de `Machine._passo_completo`,
        pelo motivo explicado lá.
        """
        self.dot += 4
        if self.dot >= self.proximo_evento:
            self._processar_evento()

    def _processar_evento(self):
        """
        Executa, em ordem, tudo o que estava marcado até o dot atual.

        Num M-cycle cabem 4 dots, e às vezes mais de um evento: na virada de
        linha, o 452, o 453, o 454 e o 455 caem quase sempre no mesmo M-cycle.
        Eles são processados um por um, na ordem, e é isso que faz as bordas do
        sinal de interrupção saírem certas — um sinal que cai no 453 e sobe no
        454 é uma borda de subida, e gera interrupção, mesmo que a CPU nunca
        consiga observar o instante em que ele esteve baixo.
        """
        while True:
            limite = self.lim
            if self.adiado_em <= self.dot:
                # Um pedido que a CPU em HALT só enxerga um M-cycle depois.
                self.bus.if_ |= self.adiado
                self.adiado = 0
                self.adiado_em = SEM_EVENTO
            elif self.irq_em <= limite and self.irq_em <= self.dot:
                # Uma interrupção de STAT decidida antes, saindo agora.
                self._levantar(IRQ_STAT, self.irq_em - 1)
                self.irq_em = SEM_EVENTO
            elif limite <= self.dot:
                self.agora = limite - 1
                self._executar(self.evento)
            else:
                break
        self._reprogramar()

    def _reprogramar(self):
        """Recalcula o dot do próximo evento, de qualquer tipo."""
        p = self.lim
        if self.irq_em < p:
            p = self.irq_em
        if self.adiado_em < p:
            p = self.adiado_em
        self.proximo_evento = p

    def _levantar(self, bit, tick):
        """
        Pede uma interrupção à CPU, gerada pela PPU no dot `tick`.

        O pedido nem sempre é visto no mesmo instante. A CPU confere os pedidos
        a cada dot, mas, se estiver em HALT, um pedido que chegue no segundo ou
        no terceiro dot do M-cycle só a acorda um M-cycle depois — o circuito
        que a tira do HALT é mais lento que o que interrompe uma instrução. As
        ROMs `intr_2_*` da Mooneye esperam a interrupção do modo 2 em HALT e
        medem exatamente essa diferença. [DocBoy, tabela INTERRUPTS_TIMINGS]
        """
        if tick >= self.dot - 2 and self.bus.cpu.halted:
            self.adiado |= bit
            self.adiado_em = self.dot + 1
        else:
            self.bus.if_ |= bit

    def proximo_evento_linha(self):
        """O dot a partir do qual o próximo evento da linha vale."""
        ev = self.evento
        if ev == E_HBLANK:
            return self.dot_hblank + 1
        if ev == E_HBLANK_L0_A:
            return self.dot_hblank + 2
        if ev == E_HBLANK_L0_B:
            return self.dot_hblank + 3
        return DOT_DO_EVENTO[ev] + 1

    def _agendar(self, evento):
        """Marca o próximo evento da linha e guarda o dot em que ele vale."""
        self.evento = evento
        lim = _LIMITE_FIXO.get(evento)
        self.lim = lim if lim is not None else self.proximo_evento_linha()

    def _executar(self, ev):
        """
        Um evento da linha.

        Os ramos estão na ordem de frequência — os seis de toda linha visível
        primeiro —, porque esta cadeia de `if` roda quase mil vezes por quadro.
        """
        if ev == E_MODO3:
            # O STAT mostra o modo 3 um dot antes de a transferência começar.
            self._modo(3)
            if self.linha0_ao_ligar:
                self._agendar(E_PIXELS)
                return
            # Numa linha normal, os barramentos já estavam travados desde o
            # dot 77, com a OAM livre por um instante nos dots 75 e 76. Até
            # aqui isso foi calculado na hora de cada acesso (ver
            # `_trava_no_modo2`); daqui em diante vale o estado guardado, e o
            # histórico serve às escritas que chegam atrasadas.
            base = self.bus.cycles - self.dot
            self.hist_oam = [(base + 75, True), (base + 77, False)]
            self.hist_vram = [(base + 77, False)]
            self.oam_travada = True
            self.vram_travada = True
            self._iniciar_modo3()
            self._agendar(E_HBLANK)

        elif ev == E_HBLANK:
            self.em_modo3 = False
            if self.linha0_ao_ligar:
                # Na primeira linha depois de ligar o vídeo, o modo 0 só aparece
                # 2 dots depois do fim do desenho.
                self._agendar(E_HBLANK_L0_A)
                return
            self._entrar_hblank()

        elif ev == E_IRQ_OAM:
            # A interrupção do modo 2 da PRÓXIMA linha é decidida aqui, ainda no
            # H-Blank, e não junto com os outros eventos do STAT.
            self._irq_modo2(ultima=self.ly == ALTURA - 1)
            self._agendar(E_LY)

        elif ev == E_LY:
            if self.ly < ALTURA - 1:
                self._travar(True, self.vram_travada)
            self.ly += 1
            # A comparação LY=LYC fica desligada por um dot enquanto o LY muda.
            self.lyc_ligada = False
            self._janela_armar()
            self._atualizar_stat()
            self._agendar(E_LYC)

        elif ev == E_LYC:
            self.lyc_ligada = True
            self.ly_cmp = self.ly
            if self.ly < ALTURA:
                self._modo(2)
            elif self.ly == ALTURA:
                self._modo(1)
            self._atualizar_stat()
            self._agendar(E_LINHA)

        elif ev == E_LINHA:
            if self.ly == ALTURA:
                # A linha 144 é a primeira invisível: o quadro está pronto. É
                # daqui que sai a interrupção de V-Blank, e é ela que acorda o
                # jogo para atualizar os gráficos.
                self._levantar(IRQ_VBLANK, self.agora)
                self.frame_pronto = True
            self._virar_linha()
            if self.ly < ALTURA:
                self._agendar(E_MODO3)
            elif self.ly == LINHAS_TOTAIS - 1:
                self._agendar(E_153_LY0)
            else:
                self._agendar(E_LY)

        elif ev == E_PIXELS:
            self._travar(True, True)
            self._iniciar_modo3()
            self._agendar(E_HBLANK)

        elif ev == E_HBLANK_L0_A:
            self._travar(False, False)
            self._agendar(E_HBLANK_L0_B)

        elif ev == E_HBLANK_L0_B:
            self.linha0_ao_ligar = False
            self._entrar_hblank()

        elif ev == E_153_LY0:
            # A linha 153 é a mais curta das esquisitices: o LY volta a 0 logo
            # no começo dela, e a tela passa uma linha inteira do V-Blank
            # dizendo que está na linha 0.
            self.ly = 0
            self._janela_armar()
            self._agendar(E_153_LYC_OFF)

        elif ev == E_153_LYC_OFF:
            self.lyc_ligada = False
            self._atualizar_stat()
            self._agendar(E_153_LYC_ON)

        elif ev == E_153_LYC_ON:
            self.lyc_ligada = True
            self.ly_cmp = 0
            self._atualizar_stat()
            self._agendar(E_153_FIM)

        elif ev == E_153_FIM:
            # O V-Blank acaba internamente aqui, mas por 3 dots o STAT mostra
            # modo 0 em vez de 1 ou 2.
            self._travar(True, self.vram_travada)
            self.modo_int = 2
            self.modo = 0
            self._atualizar_stat()
            self._agendar(E_QUADRO)

        elif ev == E_QUADRO:
            # Quadro novo.
            self._virar_linha()
            self.janela_no_quadro = False
            self.wly = 0xFF
            self._janela_armar()
            self.modo = 2
            self._irq_modo2(ultima=False)
            self._agendar(E_MODO3)

    def _virar_linha(self):
        """O contador de dots volta a 0; o que estava agendado acompanha."""
        self.dot -= DOTS_POR_LINHA
        self.agora -= DOTS_POR_LINHA
        if self.irq_em != SEM_EVENTO:
            self.irq_em -= DOTS_POR_LINHA
        if self.adiado_em != SEM_EVENTO:
            self.adiado_em -= DOTS_POR_LINHA

    def _entrar_hblank(self):
        self._travar(False, False)
        self._modo(0)
        self._atualizar_stat()
        self._agendar(E_IRQ_OAM)

    # ==================================================================
    # STAT e interrupções
    # ==================================================================
    def _modo(self, modo):
        """Troca o modo — o que o STAT mostra e o que a PPU está fazendo."""
        self.modo = modo
        self.modo_int = modo

    def _mudar_modo(self, modo):
        """
        Força um modo e as travas que vão com ele.

        Não é usado pela varredura, que trava e destrava os barramentos nos dots
        exatos em que o hardware o faz. Existe para os testes que examinam o
        bloqueio de memória isoladamente.
        """
        self._modo(modo)
        self.oam_travada = modo >= 2
        self.vram_travada = modo == 3
        self.hist_oam = []
        self.hist_vram = []

    def posicionar(self, ly):
        """
        Leva a varredura ao dot 0 de uma linha visível, como se tivesse chegado
        lá sozinha. Para testes e depuração.
        """
        self.ly = self.ly_cmp = ly
        self.dot = 0
        self.lyc_ligada = True
        self.linha0_ao_ligar = False
        self.em_modo3 = False
        self.irq_em = SEM_EVENTO
        self.adiado = 0
        self.adiado_em = SEM_EVENTO
        self._mudar_modo(2)
        self._agendar(E_MODO3)
        self._reprogramar()

    def _travar(self, oam, vram):
        """Muda as travas dos barramentos, guardando quando foi."""
        t = self.bus.cycles - self.dot + self.agora
        if oam != self.oam_travada:
            self.hist_oam.append((t, self.oam_travada))
            if len(self.hist_oam) > 4:
                del self.hist_oam[0]
            self.oam_travada = oam
        if vram != self.vram_travada:
            self.hist_vram.append((t, self.vram_travada))
            if len(self.hist_vram) > 4:
                del self.hist_vram[0]
            self.vram_travada = vram

    def _travada_na_escrita(self, hist, atual):
        """
        A trava como estava no instante de uma escrita da CPU.

        A escrita acontece 2 dots antes do fim do M-cycle; uma troca de trava
        nesses 2 dots ainda não valia para ela.
        """
        limite = self.bus.cycles - FASE_ESCRITA
        if not hist or hist[-1][0] < limite:
            return atual
        for t, antes in hist:
            if t >= limite:
                return antes
        return atual

    def _lyc_igual(self):
        return self.lyc_ligada and self.lyc == self.ly_cmp

    def _sinal_stat(self, enables=None):
        """
        O sinal combinado de interrupção do STAT, neste instante.

        O STAT permite ao jogo pedir aviso em quatro situações: entrada em cada
        um dos três modos, e chegada a uma linha específica (LY == LYC). A
        segunda é a mais usada — é com ela que se muda a paleta ou a rolagem no
        meio da tela, criando efeitos que o hardware sozinho não faria.

        As fontes não são independentes: são combinadas num OU, e a interrupção
        só sai na BORDA DE SUBIDA do sinal combinado. Se duas fontes ficam
        ativas ao mesmo tempo, sai UMA interrupção só; e se uma fonte já
        mantinha o sinal ligado, a segunda não gera nada. Isso se chama "STAT
        blocking", e jogos dependem dele.

        Dois detalhes do DMG: a fonte do modo 2 não entra aqui — ela é avaliada
        só na troca de linha, em `_irq_modo2` —, e no V-Blank tanto o bit do
        modo 1 quanto o do modo 2 ligam o sinal.
        """
        s = self.stat if enables is None else enables
        if (s & 0x40) and self._lyc_igual():
            return True
        m = self.modo_int
        if m == 0:
            return bool(s & 0x08)
        if m == 1:
            return bool(s & 0x30)
        return False

    def _atualizar_stat(self):
        """
        Reavalia o sinal e agenda a interrupção numa borda de subida.

        É o mesmo que `_sinal_stat`, escrito por extenso: roda várias vezes por
        linha, e o caso mais comum — nenhuma fonte ligada — sai na primeira
        comparação.
        """
        s = self.stat
        if not s & 0x78:
            self.linha_stat = False
            return
        if s & 0x40 and self.lyc_ligada and self.lyc == self.ly_cmp:
            sinal = True
        else:
            m = self.modo_int
            sinal = bool((m == 0 and s & 0x08) or (m == 1 and s & 0x30))
        if sinal and not self.linha_stat:
            self._pedir_irq_stat()
        self.linha_stat = sinal

    def _pedir_irq_stat(self):
        """
        Agenda a interrupção de STAT para o dot seguinte ao atual.

        No chip, o pedido sai 1 dot depois da borda que o causou. Quase sempre
        isso cai no mesmo M-cycle e não faz diferença; quando a borda acontece
        no último dot de um M-cycle, a CPU só fica sabendo no seguinte.
        """
        quando = self.agora + ATRASO_IRQ_STAT
        if quando <= self.dot:
            self._levantar(IRQ_STAT, quando - 1)
        elif quando < self.irq_em:
            self.irq_em = quando

    def _irq_modo2(self, ultima):
        """
        A interrupção do modo 2, decidida no fim da linha anterior.

        Ela não segue a regra de borda do resto do STAT. É avaliada uma vez só,
        na troca de linha, e sai na hora. O que vem depois é a parte estranha,
        medida em hardware e sem explicação elegante: o estado guardado do sinal
        só é atualizado se a comparação LY=LYC for valer para a PRÓXIMA linha.
        [daid/ppu_scanline_bgp]
        """
        lyc_int = self.stat & 0x40
        irq = bool(self.stat & 0x20) or bool(lyc_int and self.lyc_ligada
                                              and self.lyc == self.ly_cmp)
        if irq and not self.linha_stat:
            self._levantar(IRQ_STAT, self.agora)
        if not ultima and lyc_int and self.lyc == ((self.ly_cmp + 1) & 0xFF):
            self.linha_stat = irq

    def _janela_armar(self):
        if not self.janela_no_quadro and (self.lcdc & 0x20) and self.ly == self.wy:
            self.janela_no_quadro = True

    # ==================================================================
    # Modo 3
    # ==================================================================
    def _iniciar_modo3(self):
        """
        Começa o desenho da linha — e já o termina.

        A linha é desenhada aqui, de uma vez. Isso é possível porque, a partir
        deste instante, nada que a CPU faça pode mudar a imagem... a não ser
        escrever num registrador de vídeo. Se isso acontecer, `escrever_reg`
        manda desenhar a linha de novo pelo motor exato de `fifo.py`, agora
        sabendo em qual dot a escrita chegou.

        Há dois caminhos para a mesma resposta:

        O MOTOR (`fifo.Linha`) imita a PPU dot a dot. É a fonte da verdade, e é
        ele que passa nas ROMs da Mealybug. Mas é caro: em Python, simular cada
        dot de cada linha custaria mais do que o quadro inteiro tem de tempo.

        O ATALHO (`_desenhar_rapido`) desenha tile a tile, como um emulador
        comum. Numa linha sem escritas no meio do desenho, a imagem que ele
        produz é idêntica à do motor — `tests/test_fifo.py` confere isso com
        milhares de linhas aleatórias. O que o atalho não sabe calcular é QUANTO
        o desenho dura; isso vem de `_duracao`, que pergunta ao próprio motor e
        guarda a resposta.

        O atalho fica de fora em dois casos raros, em que a imagem depende de
        detalhes da fila de pixels: a janela começando nos 8 primeiros pixels
        (WX < 8), e a janela armada mas fora desta linha — situação em que o
        hardware às vezes insere um pixel a mais (ver `fifo.Linha._empurrar`).
        """
        self.em_modo3 = True
        self.regs_modo3 = (self.lcdc, self.scx, self.scy, self.bgp, self.obp0,
                           self.obp1, self.wx, self.wy, self.janela_no_quadro,
                           self.wly)
        if self.linha0_ao_ligar:
            # A primeira linha depois de ligar não procura sprites.
            sprites = {}
        else:
            sprites = self._sprites_da_linha()
        self.sprites_modo3 = sprites
        self.escritas_modo3 = []

        lcdc = self.lcdc
        wx = self.wx
        armada = self.janela_no_quadro
        janela = bool(armada and (lcdc & 0x20) and wx <= 166)
        com_sprites = bool(lcdc & 0x02 and sprites)

        # O defeito do pixel 0 (ver `fifo.Linha._empurrar`): com a janela
        # armada mas fora desta linha, se o buscador empurrar um tile justo com
        # LX == WX, entra um pixel de cor 0 e o resto da linha anda 1 pixel. Sem
        # sprites, os empurrões caem sempre nas colunas 7 - SCX%8 + 8n, então dá
        # para saber de antemão; com sprites, só o motor sabe.
        defeito = -1
        if armada and not janela and wx <= 166:
            if com_sprites:
                self._rodar_linha()
                return
            if (wx + self.scx) & 7 == 7:
                if wx < 7:
                    self._rodar_linha()
                    return
                defeito = wx - 7
        if janela and wx < LIMITE_WX:
            self._rodar_linha()
            return

        if com_sprites:
            colunas = []
            for x, lista in sprites.items():
                colunas.extend([x] * len(lista))
            colunas.sort()
            colunas = tuple(colunas)
        else:
            colunas = ()
        chave = (self.scx & 7, lcdc & 0x22, wx if janela else 255, colunas,
                 wx if armada and not janela else 255)
        fim = _DURACAO.get(chave)
        if fim is None:
            fim = self._duracao(chave)
        self.dot_hblank = fim

        if janela:
            # O contador de linhas da janela anda a cada linha em que ela
            # aparece — mesmo quando o desenho é pulado.
            self.wly = (self.wly + 1) & 0xFF
        if self.renderizar:
            self._desenhar_rapido(janela, sprites, defeito)

    def _sprites_da_linha(self):
        """
        Os sprites desta linha — o mesmo que `fifo.sprites_da_linha`, mais rápido.

        Procurar, em cada uma das 144 linhas, quais dos 40 sprites a cruzam são
        5.760 comparações por quadro. Mas a tabela de sprites quase nunca muda no
        meio do quadro: os jogos a atualizam de uma vez, por DMA, no V-Blank.
        Então a busca é feita ao contrário e uma vez só — cada sprite se anota
        nas linhas que ocupa — e refeita apenas quando a OAM ou o tamanho dos
        sprites mudar.
        """
        alto = self.lcdc & 0x04
        if self.oam_mudou or alto != self._tab_alto:
            self._tab_alto = alto
            self.oam_mudou = False
            altura = 16 if alto else 8
            tab = [[] for _ in range(ALTURA)]
            oam = self.oam
            for i in range(40):
                y = oam[i << 2]
                sy = y - 16
                ini = sy if sy > 0 else 0
                fim = sy + altura if sy + altura < ALTURA else ALTURA
                if ini >= fim:
                    continue
                item = (i, y, oam[(i << 2) + 1])
                for ly in range(ini, fim):
                    linha = tab[ly]
                    if len(linha) < 10:      # o limite de 10 por linha
                        linha.append(item)
            self._tab_sprites = tab
        linha = self._tab_sprites[self.ly]
        if not linha:
            return {}
        por_coluna = {}
        for i, y, x in linha:
            if x < 168:
                if x in por_coluna:
                    por_coluna[x].append((i, y))
                else:
                    por_coluna[x] = [(i, y)]
        return por_coluna

    def _duracao(self, chave):
        """
        Quanto dura o modo 3 numa linha com esta configuração.

        A duração só depende de quatro coisas: a rolagem fina, se sprites e
        janela estão ligados, a coluna em que a janela começa e as colunas dos
        sprites. Nem o conteúdo dos tiles, nem as paletas, nem a linha da tela
        importam. Por isso a resposta do motor pode ser guardada e reaproveitada:
        num jogo, as mesmas combinações se repetem linha após linha, quadro após
        quadro, e o motor quase nunca precisa rodar.
        """
        scx_fino, bits, wx, colunas, wx_armada = chave
        lcdc = 0x81 | bits
        sprites = {}
        for i, x in enumerate(colunas):
            sprites.setdefault(x, []).append((i, 16))
        r = self.regs_modo3
        if wx != 255:
            wx_motor, armada = wx, True
        elif wx_armada != 255:
            wx_motor, armada = wx_armada, True
        else:
            wx_motor, armada = 0, False
        # WY = 1 com LY = 0: a janela não se arma sozinha durante a simulação.
        self.regs_modo3 = (lcdc, scx_fino, 0, 0, 0, 0, wx_motor, 1, armada, 0xFF)
        try:
            linha = Linha(self, sprites, [], None, 0)
            linha.ly = 0
            fim = linha.rodar()
        finally:
            self.regs_modo3 = r
        if len(_DURACAO) > 4096:
            _DURACAO.clear()
        _DURACAO[chave] = fim
        return fim

    def _desenhar_rapido(self, janela, sprites, defeito=-1):
        """
        Desenha a linha tile a tile, sem a fila de pixels.

        Trabalhar por tile, e não por pixel, é o que torna isto rápido: o laço
        fica oito vezes mais curto, e a paleta é aplicada nos 8 pixels de uma
        vez com `bytes.translate`, que roda em C.
        """
        base = self.ly * LARGURA
        lcdc = self.lcdc
        fb = self.framebuffer
        cores_bg = self._cor_bg_linha
        if lcdc & 0x01:
            self._desenhar_fundo(base, janela)
        else:
            # Com o bit 0 do LCDC desligado, fundo e janela somem: a linha fica
            # branca — o tom 0, e não a cor 0 da paleta.
            fb[base:base + LARGURA] = bytes(LARGURA)
            cores_bg[:] = bytes(LARGURA)
        if defeito >= 0:
            # O pixel 0 inserido pelo defeito da janela, e tudo à direita dele
            # um pixel adiante. O último pixel do fundo sai da tela.
            p = defeito
            fb[base + p + 1:base + LARGURA] = fb[base + p:base + LARGURA - 1]
            fb[base + p] = (self.bgp & 3) if lcdc & 0x01 else 0
            cores_bg[p + 1:] = cores_bg[p:LARGURA - 1]
            cores_bg[p] = 0
        if lcdc & 0x02 and sprites:
            self._desenhar_sprites(base, sprites)

    def _linhas_de_tile(self):
        """
        As linhas de tile desmontadas, em dia com a VRAM.

        Para saber se algo mudou, a área de tiles inteira (6 KB) é comparada com
        a cópia da última vez. Parece muito, mas é uma cópia e um `memcmp` em C,
        menos de meio microssegundo — e não depende de ninguém avisar: vale
        para as escritas da CPU, para a ROM de boot e para os testes que mexem
        na VRAM diretamente.

        Quando muda, só os tiles diferentes são desmontados de novo, procurados
        em blocos de 256 bytes para não comparar tile a tile à toa.
        """
        atual = bytes(memoryview(self.vram)[:0x1800])
        visto = self._tiles_vistos
        if atual != visto:
            linhas = self._linhas_tile
            for bloco in range(0, 0x1800, 256):
                if atual[bloco:bloco + 256] == visto[bloco:bloco + 256]:
                    continue
                for t in range(bloco, bloco + 256, 16):
                    if atual[t:t + 16] == visto[t:t + 16]:
                        continue
                    pos = t >> 1                 # (t // 16) * 8
                    for y in range(8):
                        e = t + 2 * y
                        linhas[pos + y] = TILE[(atual[e + 1] << 8) | atual[e]]
            self._tiles_vistos = atual
        return self._linhas_tile

    def _desenhar_fundo(self, base, janela):
        """
        O fundo e a janela desta linha.

        Uma linha do fundo é uma fileira do mapa: 32 tiles lado a lado, 256
        pixels, dos quais a tela mostra 160 a partir do SCX — dando a volta no
        fim, porque o mapa é um cilindro. A fileira inteira é montada por
        colagem (ver `_linhas_de_tile`) e recortada, e a paleta é aplicada nos
        160 pixels de uma vez com `bytes.translate`.

        O resultado é o mesmo do desenho tile a tile, que continua logo abaixo
        para os casos fora do comum (a janela começando fora da tela).
        """
        wx_inicio = self.wx - 7
        fim_bg = wx_inicio if janela else LARGURA
        if not 0 <= fim_bg <= LARGURA:
            self._desenhar_fundo_por_tile(base, janela)
            return

        vram = self.vram
        linhas = self._linhas_de_tile()
        pega = linhas.__getitem__
        lcdc = self.lcdc
        modo_8000 = (lcdc & 0x10) != 0
        traducao = TRADUCAO[self.bgp]
        fb = self.framebuffer
        cores_bg = self._cor_bg_linha

        if fim_bg:
            y = (self.ly + self.scy) & 0xFF
            mapa = (0x1C00 if lcdc & 0x08 else 0x1800) + ((y >> 3) << 5)
            posicao = (_POSICAO_8000 if modo_8000 else _POSICAO_8800)[y & 7]
            fileira = b"".join(map(pega, map(posicao.__getitem__,
                                             vram[mapa:mapa + 32])))
            x = self.scx
            if x + fim_bg <= 256:
                trecho = fileira[x:x + fim_bg]
            else:
                trecho = fileira[x:] + fileira[:x + fim_bg - 256]
            cores_bg[:fim_bg] = trecho
            fb[base:base + fim_bg] = trecho.translate(traducao)

        if not janela or fim_bg == LARGURA:
            return
        # A janela não usa SCX nem SCY: ela sempre começa do seu próprio canto
        # superior esquerdo, e por isso tem contador de linha próprio.
        y = self.wly
        mapa = (0x1C00 if lcdc & 0x40 else 0x1800) + ((y >> 3) << 5)
        posicao = (_POSICAO_8000 if modo_8000 else _POSICAO_8800)[y & 7]
        largura = LARGURA - fim_bg
        trecho = b"".join(map(pega, map(posicao.__getitem__,
                                        vram[mapa:mapa + ((largura + 7) >> 3)])))
        trecho = trecho[:largura]
        cores_bg[fim_bg:] = trecho
        fb[base + fim_bg:base + LARGURA] = trecho.translate(traducao)

    def _desenhar_fundo_por_tile(self, base, janela):
        """
        O fundo e a janela desta linha, tile a tile. O caminho de reserva de
        `_desenhar_fundo`.
        """
        vram = self.vram
        fb = self.framebuffer
        cores_bg = self._cor_bg_linha
        bgp = self.bgp
        traducao = TRADUCAO[bgp]

        # Onde os tiles estão guardados. O LCDC escolhe entre dois esquemas de
        # endereçamento, e a diferença é o tipo do índice: no modo 0x8000 ele é
        # um número comum de 0 a 255; no modo 0x8800 ele é COM SINAL, de -128 a
        # 127, contado a partir de 0x9000.
        modo_8000 = (self.lcdc & 0x10) != 0
        mapa_bg = 0x1C00 if (self.lcdc & 0x08) else 0x1800
        mapa_jn = 0x1C00 if (self.lcdc & 0x40) else 0x1800

        # O WX tem 7 somados por causa de como o hardware conta: WX=7 é a
        # margem esquerda da tela.
        wx_inicio = self.wx - 7
        fim_bg = wx_inicio if janela else LARGURA

        # ---------------- Fundo ----------------
        # `& 0xFF` faz a grade dar a volta: passar do fim do mapa retorna ao
        # começo, e o cenário se repete sem custo nenhum.
        y = (self.ly + self.scy) & 0xFF
        base_mapa = mapa_bg + ((y >> 3) << 5)
        deslocamento = (y & 7) << 1

        x = 0
        col = self.scx & 0xFF
        while x < fim_bg:
            n = vram[base_mapa + (col >> 3)]
            end = (n << 4) if modo_8000 else 0x1000 + ((n ^ 0x80) - 0x80) * 16
            b0 = vram[end + deslocamento]
            b1 = vram[end + deslocamento + 1]
            chave = (b1 << 8) | b0
            linha = TILE[chave]

            # Quantos pixels deste tile entram na tela. Só o primeiro e o último
            # da linha costumam ficar cortados, por causa da rolagem fina.
            dentro = col & 7
            quantos = 8 - dentro
            if x + quantos > fim_bg:
                quantos = fim_bg - x

            if dentro == 0 and quantos == 8:
                cores_bg[x:x + 8] = linha
                fb[base + x:base + x + 8] = linha_traduzida(chave, bgp)
            else:
                pedaco = linha[dentro:dentro + quantos]
                cores_bg[x:x + quantos] = pedaco
                fb[base + x:base + x + quantos] = pedaco.translate(traducao)

            x += quantos
            col = (col + quantos) & 0xFF

        # ---------------- Janela ----------------
        if not janela:
            return
        # A janela não usa SCX nem SCY: ela sempre começa do seu próprio canto
        # superior esquerdo, e por isso tem contador de linha próprio.
        y = self.wly
        base_mapa = mapa_jn + ((y >> 3) << 5)
        deslocamento = (y & 7) << 1

        x = fim_bg
        col = 0
        while x < LARGURA:
            n = vram[base_mapa + ((col >> 3) & 31)]
            end = (n << 4) if modo_8000 else 0x1000 + ((n ^ 0x80) - 0x80) * 16
            b0 = vram[end + deslocamento]
            b1 = vram[end + deslocamento + 1]
            chave = (b1 << 8) | b0
            quantos = 8 if x + 8 <= LARGURA else LARGURA - x
            if quantos == 8:
                cores_bg[x:x + 8] = TILE[chave]
                fb[base + x:base + x + 8] = linha_traduzida(chave, bgp)
            else:
                pedaco = TILE[chave][:quantos]
                cores_bg[x:x + quantos] = pedaco
                fb[base + x:base + x + quantos] = pedaco.translate(traducao)
            x += quantos
            col += 8

    def _desenhar_sprites(self, base, sprites):
        """
        Os sprites desta linha, por cima do fundo.

        Duas regras decidem o que fica visível quando as coisas se sobrepõem.

        ENTRE SPRITES, na DMG, ganha o de menor X; havendo empate, o que vier
        antes na tabela. Como aqui o desenho é por sobrescrita, a lista é
        percorrida do MENOS para o MAIS prioritário, e o vencedor pinta por
        último.

        ENTRE SPRITE E FUNDO, o bit 7 dos atributos decide. Ligado, o sprite
        passa a ficar ATRÁS de qualquer pixel de fundo que não seja da cor 0. É
        assim que um personagem some atrás de um arbusto.
        """
        vram = self.vram
        oam = self.oam
        fb = self.framebuffer
        cores_bg = self._cor_bg_linha
        alto = self.lcdc & 0x04
        mascara = 15 if alto else 7
        bg_ligado = self.lcdc & 0x01

        # Do MAIS para o menos prioritário: X menor primeiro; no empate, o de
        # índice menor na OAM. Cada pixel fica com o primeiro sprite opaco que o
        # reivindicar — exatamente como a fila de sprites do hardware, que só
        # guarda o pixel vencedor. Isso importa num caso: se o vencedor está
        # "atrás do fundo" e o fundo ali não é cor 0, aparece o FUNDO, mesmo que
        # um sprite de menor prioridade esteja por baixo.
        ordem = sorted((x, num, y) for x, lista in sprites.items()
                       for num, y in lista)
        ocupado = bytearray(LARGURA)
        for ox, num, oy in ordem:
            sx = ox - 8
            if sx >= LARGURA:
                continue
            n = num << 2
            tile = oam[n + 2]
            flags = oam[n + 3]
            linha = (self.ly - ((oy - 16) & 0xFF)) & mascara
            if flags & 0x40:                        # espelhado na vertical
                linha ^= mascara
            # Em modo 8x16 o bit 0 do número é ignorado.
            if alto:
                tile &= 0xFE
            end_tile = (tile << 4) + (linha << 1)
            chave = (vram[end_tile + 1] << 8) | vram[end_tile]
            if not chave:
                continue                            # tile vazio: transparente
            pixels = TILE_ESPELHADO[chave] if flags & 0x20 else TILE[chave]

            traducao = TRADUCAO[self.obp1 if (flags & 0x10) else self.obp0]
            atras_do_bg = bg_ligado and (flags & 0x80)

            ini = 0 if sx >= 0 else -sx
            fim = 8 if sx + 8 <= LARGURA else LARGURA - sx
            for px in range(ini, fim):
                cor = pixels[px]
                if cor == 0:
                    # Nos sprites a cor 0 não é uma cor: é transparência.
                    continue
                x = sx + px
                if ocupado[x]:
                    continue
                ocupado[x] = 1
                if atras_do_bg and cores_bg[x] != 0:
                    continue
                fb[base + x] = traducao[cor]

    def _rodar_linha(self):
        fb = self.framebuffer if self.renderizar else None
        linha = Linha(self, self.sprites_modo3, self.escritas_modo3, fb,
                      self.ly * LARGURA)
        self.dot_hblank = linha.rodar()
        self.janela_no_quadro = linha.j_quadro
        self.wly = linha.wly

    def _escrita_no_modo3(self, addr, val):
        """
        Uma escrita da CPU num registrador de vídeo, no meio do desenho.

        Registra a escrita no dot em que ela chega e simula a linha de novo.
        Devolve False se a linha já tiver terminado — aí a escrita é comum.
        """
        t = self.dot - FASE_ESCRITA
        if t > self.dot_hblank:
            return False
        if t < 80:
            t = 80
        self.escritas_modo3.append((t, addr, val))
        # Recomeça dos valores do início do modo 3.
        r = self.regs_modo3
        self.janela_no_quadro = r[8]
        self.wly = r[9]
        self._rodar_linha()
        self._agendar(self.evento)
        self._reprogramar()
        return True

    # Nomes antigos, mantidos para os testes que examinam uma linha isolada.
    def _buscar_sprites(self):
        self.sprites_modo3 = sprites_da_linha(self.oam, self.ly, self.lcdc & 0x04)

    def _desenhar_linha(self):
        """Desenha a linha atual com os registradores de agora."""
        if self.sprites_modo3 is None or not self.em_modo3:
            self._buscar_sprites()
        self.regs_modo3 = (self.lcdc, self.scx, self.scy, self.bgp, self.obp0,
                           self.obp1, self.wx, self.wy,
                           self.janela_no_quadro or (
                               bool(self.lcdc & 0x20) and self.ly == self.wy),
                           self.wly)
        self.escritas_modo3 = []
        self._rodar_linha()
        self.sprites_modo3 = None

    @property
    def linha_janela(self):
        """Quantas linhas da janela já foram desenhadas neste quadro."""
        return (self.wly + 1) & 0xFF

    @property
    def fim_modo3(self):
        """O dot em que o modo 3 desta linha termina."""
        return self.dot_hblank + 1

    # ==================================================================
    # O bug de corrupção da OAM
    # ==================================================================
    #
    # Este é um defeito de fábrica do Game Boy original, e um dos testes mais
    # duros que existem para um emulador.
    #
    # Durante o modo 2, a PPU lê a tabela de sprites em 20 "fileiras" de 8
    # bytes, uma a cada 4 dots. Nesse chip, a porta de endereço da OAM é
    # compartilhada com o barramento da CPU — e um erro de projeto faz o
    # seguinte: se a CPU incrementar ou decrementar um registrador de 16 bits
    # cujo valor esteja na faixa FE00-FEFF nesse exato momento, a fileira que a
    # PPU está lendo é EMBARALHADA.
    #
    # Não é curiosidade acadêmica. Jogos que percorriam a tabela de sprites com
    # `inc hl` sem esperar o V-Blank exibiam sprites piscando ou deformados, e a
    # Nintendo chegou a documentar o problema para os desenvolvedores.
    #
    # As duas variantes abaixo correspondem aos dois tipos de acesso: a de
    # ESCRITA (escritas em FExx e ciclos internos que põem um registrador de 16
    # bits em FExx, como INC, DEC e PUSH) e a de LEITURA (qualquer leitura de
    # FExx, inclusive as do POP e do RET). Quem as dispara é o barramento, em
    # `machine.py`, e não as instruções. As fórmulas foram descobertas por
    # engenharia reversa, e não têm explicação elegante: são o que a lógica
    # elétrica produz quando dois sinais disputam a mesma linha.

    def _fileira_varrida(self):
        """Qual das 20 fileiras a PPU está lendo neste instante, ou None."""
        self.bus.sincronizar()
        if not self.ligado or self.modo_int != 2 or self.linha0_ao_ligar:
            return None
        t = self.dot if self.dot < 400 else self.dot - DOTS_POR_LINHA
        fileira = (t + DESLOC_OAM_BUG) >> 2
        # A fileira 0 não tem antecessora, e todas as fórmulas dependem dela.
        if fileira < 1 or fileira > 19:
            return None
        return fileira

    def _palavra(self, endereco):
        """Lê 2 bytes da OAM como um valor de 16 bits."""
        return self.oam[endereco] | (self.oam[endereco + 1] << 8)

    def _gravar_palavra(self, endereco, valor):
        """Grava um valor de 16 bits em 2 bytes da OAM."""
        self.oam[endereco] = valor & 0xFF
        self.oam[endereco + 1] = (valor >> 8) & 0xFF

    def corrupcao_oam_escrita(self):
        """
        A variante disparada por `inc rr` e `dec rr` sobre a faixa FEXX.

        A primeira palavra da fileira vira `((a ^ c) & (b ^ c)) ^ c`, onde `a` é
        o valor atual dela, `b` é a primeira palavra da fileira anterior e `c` é
        a terceira. As outras três palavras são simplesmente copiadas da fileira
        anterior.
        """
        fileira = self._fileira_varrida()
        if fileira is None:
            return

        atual = fileira * 8
        anterior = atual - 8

        a = self._palavra(atual)
        b = self._palavra(anterior)
        c = self._palavra(anterior + 4)

        self.oam_mudou = True
        self._gravar_palavra(atual, ((a ^ c) & (b ^ c)) ^ c)
        self.oam[atual + 2:atual + 8] = self.oam[anterior + 2:anterior + 8]

    def corrupcao_oam_leitura(self):
        """
        A variante disparada por uma LEITURA de FExx durante a busca de sprites.

        Aqui o padrão depende de QUAL fileira está sendo varrida, e não da
        instrução que leu. A primeira versão deste emulador tinha uma fórmula
        por instrução (uma para `ld a,(hl+)`, outra para `pop`) e errava o
        `POP`. As fórmulas abaixo são as do SameBoy, que as mediu em hardware:

            fileiras 2, 6, 10...   a anterior é recalculada a partir de quatro
                                   palavras, e copiada duas fileiras para trás
            fileiras 4, 8, 12...   idem, com variantes por fileira (a 8 é a mais
                                   estranha), copiando também quatro para trás
            as ímpares             a fórmula simples, `b | (a & c)`, gravada na
                                   fileira atual e na anterior

        Em todos os casos a fileira atual termina como cópia da anterior, e a
        fileira 16 ainda é copiada por cima da fileira 0.
        [blargg/oam_bug/8-instr_effect]
        """
        fileira = self._fileira_varrida()
        if fileira is None:
            return
        self.oam_mudou = True
        oam = self.oam
        o = fileira * 8
        w = self._palavra
        tipo = o & 0x18

        if tipo == 0x10:
            if o < 0x98:
                a, b, c, d = w(o - 16), w(o - 8), w(o), w(o - 4)
                self._gravar_palavra(o - 8, (b & (a | c | d)) | (a & c & d))
                oam[o - 16:o - 8] = oam[o - 8:o]
        elif tipo == 0x00:
            if o < 0x98:
                if o == 0x40:
                    # Na fileira 8 entram oito palavras. Alguns DMGs dão
                    # resultados não determinísticos aqui; o SameBoy (e este
                    # emulador) imitam os que dão zeros.
                    c, d, e = w(o - 4), w(o - 6), w(o - 8)
                    f, g, h = w(o - 14), w(o - 16), w(o - 32)
                    b = w(o)
                    v = (e & (h | g | (~d & f & 0xFFFF) | c | b)) | (c & g & h)
                else:
                    a, b, c, d, e = w(o), w(o - 4), w(o - 8), w(o - 16), w(o - 32)
                    if o == 0x20:
                        v = (c & (a | b | d | e)) | (a & b & d & e)
                    elif o == 0x60:
                        v = (c & (a | b | d | e)) | (b & d & e)
                    else:
                        v = c | (a & b & d & e)
                self._gravar_palavra(o - 8, v)
                anterior = bytes(oam[o - 8:o])
                oam[o - 16:o - 8] = anterior
                oam[o - 32:o - 24] = anterior
        else:
            v = w(o - 8) | (w(o) & w(o - 4))
            self._gravar_palavra(o - 8, v)
            self._gravar_palavra(o, v)

        oam[o:o + 8] = oam[o - 8:o]
        if o == 0x80:
            oam[0:8] = oam[o:o + 8]

    # ==================================================================
    # Acesso da CPU
    # ==================================================================
    #
    # Os métodos abaixo são a disputa pelo barramento que dá nome ao capítulo
    # dos modos. Não é proteção de software: são dois chips querendo a mesma
    # memória, e a PPU ganha.

    def _trava_no_modo2(self, t):
        """
        As travas no fim da busca de sprites, vistas por um acesso no dot `t`.

        Devolve (OAM travada, VRAM travada), ou None fora dessa janela. No fim
        da busca a OAM fica livre por dois dots (75 e 76) e a VRAM trava no 77
        — mudanças rápidas demais para valer um evento cada; é mais barato
        calculá-las aqui, nas raras vezes em que a CPU olha.
        [mooneye/lcdon_timing, mooneye/lcdon_write_timing]
        """
        if self.evento != E_MODO3 or self.modo_int != 2 or self.linha0_ao_ligar:
            return None
        return (not 75 <= t <= 76), t >= 77

    def ler_vram(self, addr):
        """Enquanto a PPU usa a memória de vídeo, a CPU lê 0xFF."""
        if self.ligado:
            if self.vram_travada:
                return 0xFF
            if self.evento == E_MODO3 and self.dot >= 78:
                janela = self._trava_no_modo2(self.dot - 1)
                if janela and janela[1]:
                    return 0xFF
        return self.vram[addr & 0x1FFF]

    def escrever_vram(self, addr, val):
        """Escritas com a VRAM ocupada são simplesmente descartadas."""
        if self.ligado:
            janela = self._trava_no_modo2(self.dot - FASE_ESCRITA - 1)
            if janela is not None:
                if janela[1]:
                    return
            elif self._travada_na_escrita(self.hist_vram, self.vram_travada):
                return
        self.vram[addr & 0x1FFF] = val

    def ler_oam(self, addr):
        """
        A tabela de sprites fica travada na busca de sprites e no desenho.

        A cópia automática também tranca — durante o DMA, a OAM é dele.
        """
        if self.ligado and self.oam_travada:
            janela = self._trava_no_modo2(self.dot - 1)
            if janela is None or janela[0]:
                return 0xFF
        if self.bus.dma.ativo:
            return 0xFF
        return self.oam[addr & 0xFF]

    def escrever_oam(self, addr, val):
        if self.ligado:
            janela = self._trava_no_modo2(self.dot - FASE_ESCRITA - 1)
            if janela is not None:
                if janela[0]:
                    return
            elif self._travada_na_escrita(self.hist_oam, self.oam_travada):
                return
        if self.bus.dma.ativo:
            return
        self.oam[addr & 0xFF] = val
        self.oam_mudou = True

    # --- Registradores ---
    def ler_reg(self, addr):
        if addr == 0xFF40:
            return self.lcdc
        if addr == 0xFF41:
            # O bit 7 não existe e lê sempre 1.
            if not self.ligado:
                # Com o vídeo desligado não há modo em curso: lê 0.
                return 0x80 | self.stat | (0x04 if self.lyc_flag else 0)
            modo = self.modo
            if modo == 2 and self.bus.dma.ativo:
                # Durante um DMA, a busca de sprites aparece como modo 0.
                modo = 0
            return 0x80 | self.stat | (0x04 if self._lyc_igual() else 0) | modo
        if addr == 0xFF42:
            return self.scy
        if addr == 0xFF43:
            return self.scx
        if addr == 0xFF44:
            # LY é o registrador mais lido do console: é assim que um jogo
            # descobre em que ponto da tela a PPU está.
            return self.ly
        if addr == 0xFF45:
            return self.lyc
        if addr == 0xFF47:
            return self.bgp
        if addr == 0xFF48:
            return self.obp0
        if addr == 0xFF49:
            return self.obp1
        if addr == 0xFF4A:
            return self.wy
        if addr == 0xFF4B:
            return self.wx
        return 0xFF

    def escrever_reg(self, addr, val):
        if self.em_modo3 and addr in REGS_DO_DESENHO:
            # No meio do desenho, a escrita muda a imagem a partir do pixel em
            # que chegou. O registrador em si muda normalmente logo abaixo.
            self._escrita_no_modo3(addr, val)

        if addr == 0xFF40:
            # O bit 7 do LCDC liga e desliga a tela inteira. Todo jogo desliga
            # em transições, porque com a tela apagada a memória de vídeo fica
            # livre e dá para reescrever o cenário inteiro de uma vez.
            estava = self.ligado
            self.lcdc = val
            self.ligado = (val & 0x80) != 0
            if estava and not self.ligado:
                self._desligar()
            elif not estava and self.ligado:
                self._ligar()
            elif self.ligado:
                self._janela_armar()
        elif addr == 0xFF41:
            # Os 3 bits de baixo do STAT são o estado atual da PPU: só leitura.
            #
            # O DMG tem um defeito famoso aqui. Durante 1 dot depois da escrita,
            # o STAT se comporta como se TODAS as fontes estivessem ligadas — e
            # se isso criar uma borda de subida, sai uma interrupção que o jogo
            # não pediu. Acontece em qualquer escrita no STAT durante o H-Blank,
            # o V-Blank ou com LY = LYC. Jogos como Road Rash dependem disso.
            if self.ligado:
                self.agora = self.dot - FASE_ESCRITA
                if self._sinal_stat(0x78) and not self.linha_stat:
                    self._pedir_irq_stat()
            self.stat = val & 0x78
            if self.ligado:
                self.linha_stat = self._sinal_stat()
                self._reprogramar()
        elif addr == 0xFF42:
            self.scy = val
        elif addr == 0xFF43:
            self.scx = val
        elif addr == 0xFF44:
            pass                                    # LY é só de leitura
        elif addr == 0xFF45:
            # Mudar o LYC pode criar uma coincidência na hora. A comparação o
            # enxerga com 1 dot de atraso.
            self.lyc = val
            if self.ligado:
                self.agora = self.dot - FASE_ESCRITA + 1
                self._atualizar_stat()
                self._reprogramar()
        elif addr == 0xFF47:
            self.bgp = val
        elif addr == 0xFF48:
            self.obp0 = val
        elif addr == 0xFF49:
            self.obp1 = val
        elif addr == 0xFF4A:
            self.wy = val
            if self.ligado:
                self._janela_armar()
        elif addr == 0xFF4B:
            self.wx = val

    # ==================================================================
    # Ligar e desligar
    # ==================================================================
    def _desligar(self):
        """
        Desligar o vídeo zera a varredura e apaga a tela.

        Com o LCD desligado, a PPU para de avançar e as interrupções de vídeo
        param de sair — inclusive a de V-Blank. Um laço que espere pelo fim do
        quadro nesse estado espera para sempre, e é por isso que
        `Machine.rodar_frame` tem um teto de ciclos.
        """
        self.lyc_flag = self._lyc_igual()
        self.ly = 0
        self.ly_cmp = 0
        self.dot = 0
        self.wly = 0xFF
        self.janela_no_quadro = False
        self.modo = 0
        self.modo_int = 2
        self.vram_travada = False
        self.oam_travada = False
        self.hist_vram = []
        self.hist_oam = []
        self.lyc_ligada = True
        self.em_modo3 = False
        self.irq_em = SEM_EVENTO
        if self.adiado:
            self.bus.if_ |= self.adiado
        self.adiado = 0
        self.adiado_em = SEM_EVENTO
        self.linha0_ao_ligar = True
        self.proximo_evento = SEM_EVENTO
        self.framebuffer = bytearray(LARGURA * ALTURA)

    def _ligar(self):
        """
        Religar o vídeo — e a primeira linha, que é diferente das outras.

        A varredura recomeça do dot 0 da linha 0, mas essa primeira linha não
        faz a busca de sprites: o STAT mostra modo 0 onde deveria mostrar modo
        2, a OAM fica livre, e o modo 3 começa no mesmo dot de sempre. Depois do
        desenho, o modo 0 ainda aparece 2 dots atrasado. A ROM `lcdon_timing`
        da Mooneye mede cada um desses instantes.
        """
        self.ly = 0
        self.ly_cmp = 0
        self.dot = DOTS_AO_LIGAR
        self.modo = 0
        self.modo_int = 2
        self.linha0_ao_ligar = True
        self.lyc_ligada = True
        self.vram_travada = False
        self.oam_travada = False
        self.hist_vram = []
        self.hist_oam = []
        self.irq_em = SEM_EVENTO
        self._agendar(E_MODO3)
        self._janela_armar()
        self.agora = self.dot
        self._atualizar_stat()
        self._reprogramar()

    def estado_pos_boot(self):
        """Onde a varredura está quando a ROM de boot termina. Ver LINHA_POS_BOOT."""
        self.ligado = True
        self.ly = 0
        self.ly_cmp = 0
        self.dot = DOT_POS_BOOT
        self.modo = 1
        self.modo_int = 1
        self.lyc_ligada = True
        self.vram_travada = False
        self.oam_travada = False
        self.linha0_ao_ligar = False
        self.em_modo3 = False
        self.linha_stat = False
        self.irq_em = SEM_EVENTO
        self.janela_no_quadro = False
        self.wly = 0xFF
        self._agendar(E_153_FIM)
        self.proximo_evento = self.proximo_evento_linha()

    # ==================================================================
    # Saída
    # ==================================================================
    def pegar_frame_rgb(self):
        """A tela como uma lista de cores RGB, para quem quiser exibi-la."""
        return [PALETA_DMG[c] for c in self.framebuffer]
