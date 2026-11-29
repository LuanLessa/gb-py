"""
O modo 3 por dentro — a linha desenhada pixel a pixel, como o chip faz.

`ppu.py` explica a PPU de fora: os modos, as linhas, as interrupções. Este
arquivo abre a caixa do modo 3 e reproduz o que acontece em cada um dos seus
dots. Ele existe por causa de uma pergunta que a visão de fora não responde:

    se o jogo muda a paleta NO MEIO da linha, em qual pixel a mudança aparece?

A resposta depende de saber exatamente o que a PPU estava fazendo naquele dot —
e para isso é preciso imitar a máquina que ela é por dentro.


AS DUAS FILAS E O BUSCADOR
--------------------------

A PPU não desenha a partir da memória diretamente. Ela tem duas FILAS de
pixels, uma para o fundo e outra para os sprites, e um BUSCADOR (o "fetcher")
que as abastece. A cada dot, um pixel sai da frente da fila e vai para a tela.

O buscador trabalha em passos de dois dots, sempre na mesma ordem:

    número do tile    lê no mapa qual tile vai nesta posição
    byte de baixo     lê o primeiro plano de bits da linha do tile
    byte de cima      lê o segundo plano
    empurrar          despeja os 8 pixels na fila — mas só se ela estiver VAZIA

São 6 dots para buscar 8 pixels, que levam 8 dots para sair. O buscador é mais
rápido que a tela, e fica esperando na etapa de empurrar até a fila esvaziar.

Isso tem uma consequência que este arquivo inteiro explora: o buscador lê o
mapa, o byte de baixo e o byte de cima em INSTANTES DIFERENTES. Um registrador
que mude entre essas leituras é visto por umas e não por outras. É assim que se
consegue, por exemplo, o byte de baixo de um tile combinado com o byte de cima de
outro — e as ROMs da Mealybug conferem exatamente essas misturas.


O COMEÇO DA LINHA
-----------------

A linha não começa limpa. A primeira busca enche a fila com 8 pixels que são
jogados fora (a PPU os descarta enquanto o contador LX vai de 0 a 7), e só a
partir do LX 8 os pixels vão para a tela. Antes disso, se SCX não for múltiplo
de 8, mais SCX % 8 pixels são descartados sem nem contar — é assim que a rolagem
fina funciona. Daí o modo 3 ter 172 dots no mínimo: 160 pixels, mais 8
descartados, mais os 3 dots da busca inicial, mais 1 de transição.


SPRITES E JANELA
----------------

Quando o LX chega na coluna de um sprite, a fila de fundo PARA. O buscador
termina o que estava fazendo, guarda o resultado de lado e vai buscar o sprite
(6 dots), cujos pixels são misturados na fila de sprites. Esse atraso é o que
torna o modo 3 mais longo em linhas com sprites.

A janela é ainda mais drástica: quando o LX alcança o WX, a fila de fundo é
esvaziada e o buscador recomeça, agora lendo do mapa da janela.


A FONTE
-------

O comportamento abaixo segue o do DocBoy (github.com/Docheinstein/docboy), um
emulador em C++ que passa nas ROMs da Mealybug. Os nomes das etapas são os
dele, para que seja possível conferir um contra o outro, e cada esquisitice
traz o nome do teste que a exige.


POR QUE NÃO RODA SEMPRE DOT A DOT
---------------------------------

Python é lento demais para simular 70 mil dots por quadro, um por um, e ainda
emular o resto do console em tempo real. Mas o comportamento da fila é
REGULAR: longe de sprites, da borda da janela e de escritas da CPU, cada grupo
de 8 dots faz exatamente a mesma coisa — encher a fila, buscar o próximo tile,
esvaziar a fila. `_bloco` reconhece essa situação e avança os 8 dots de uma vez,
com o mesmo resultado que a simulação dot a dot daria.

A simulação fina só roda onde algo acontece. Uma linha comum de jogo passa
quase inteira pelos blocos.
"""

# ----------------------------------------------------------------------
# Os estados
# ----------------------------------------------------------------------
# Estados da transferência de pixels (o "tick_selector" do DocBoy).
P_INICIAL = 0       # os 3 dots da busca inicial, antes de qualquer pixel
P_DESCARTE = 1      # descartando SCX % 8 pixels, sem contar LX
P_DESCARTE_WX0 = 2  # um dot perdido quando a janela liga em WX=0 com SCX%8>0
P_LX0 = 3           # LX de 0 a 7: os pixels saem da fila mas não vão à tela
P_LX8 = 4           # LX de 8 a 167: os pixels vão à tela

# Estados do buscador. Cada etapa tem duas metades (_0 e _1) porque cada uma
# dura dois dots, e algumas coisas acontecem só na primeira metade.
F_BGWIN_TILE0 = 0
F_BG_TILE1 = 1
F_BG_BAIXO0 = 2
F_BG_BAIXO1 = 3
F_BG_ALTO0 = 4
F_BG_ALTO1 = 5
F_JN_TILE0 = 6
F_JN_TILE1 = 7
F_JN_BAIXO0 = 8
F_JN_BAIXO1 = 9
F_JN_ALTO0 = 10
F_JN_ALTO1 = 11
F_OBJ_TILE0 = 12
F_OBJ_TILE1 = 13
F_OBJ_BAIXO0 = 14
F_OBJ_BAIXO1 = 15
F_OBJ_ALTO0 = 16
F_OBJ_ALTO1 = 17
F_PARADO = 18


def _desmontar(baixo, alto):
    """Os 8 índices de cor de uma linha de tile, do pixel da esquerda para a direita."""
    return [(((alto >> b) & 1) << 1) | ((baixo >> b) & 1) for b in range(7, -1, -1)]


class _Tiles(dict):
    """
    TILE[alto << 8 | baixo] → os 8 índices de cor, como `bytes`.

    Um dicionário que se preenche sozinho na primeira consulta de cada chave.
    Montar as 65.536 combinações de uma vez custaria meio segundo na abertura
    do programa; assim, só as que aparecem de fato são montadas.
    """
    __slots__ = ("espelhado",)

    def __init__(self, espelhado):
        super().__init__()
        self.espelhado = espelhado

    def __missing__(self, chave):
        px = bytes(_desmontar(chave & 0xFF, chave >> 8))
        if self.espelhado:
            px = px[::-1]
        self[chave] = px
        return px


TILE = _Tiles(False)
TILE_ESPELHADO = _Tiles(True)


class Linha:
    """
    O estado de UMA linha em transferência de pixels.

    A PPU cria uma destas no início do modo 3, roda até o fim e guarda o
    resultado. Se a CPU escrever num registrador de vídeo no meio da linha, a
    PPU roda a linha DE NOVO desde o começo, agora sabendo em qual dot cada
    escrita aconteceu. Recomeçar parece desperdício, mas é o que mantém isto
    simples: a linha é uma função pura dos registradores no início do modo 3,
    da memória de vídeo (que a CPU não consegue mexer durante o modo 3) e da
    lista de escritas.
    """

    __slots__ = (
        "ppu", "vram", "oam", "fb", "base",
        # registradores, como a PPU os vê, e o valor do dot anterior
        "lcdc", "lcdc_ant", "scx", "scy", "bgp", "bgp_ant", "obp0", "obp1",
        "wx", "wx_ant", "wy", "ly",
        # contadores
        "tick", "lx", "estado", "f",
        "descartar", "descartados",
        # filas
        "bg", "bgi", "obj", "obji",
        # buscador
        "enchimento_pendente", "empurrar_ok", "buscando_sprite",
        "bw_lx", "bw_tile", "bw_mapa", "end_dados", "baixo", "alto",
        "guardado", "g_baixo", "g_alto",
        "of_num", "of_y", "of_tile", "of_attr",
        # janela
        "j_ativando", "j_ativa", "j_recem", "j_quadro", "j_x", "wly",
        # sprites desta linha, por coluna
        "sprites", "colunas",
        # escritas da CPU: lista de (tick, endereço, valor), e a próxima
        "escritas", "ie", "prox_escrita",
        "fim",
    )

    def __init__(self, ppu, sprites, escritas, fb, base):
        self.ppu = ppu
        self.vram = ppu.vram
        self.oam = ppu.oam
        self.fb = fb
        self.base = base

        # Os valores no início do modo 3. As escritas da lista são aplicadas
        # por cima, no dot em que aconteceram.
        r = ppu.regs_modo3
        self.lcdc = self.lcdc_ant = r[0]
        self.scx, self.scy = r[1], r[2]
        self.bgp = self.bgp_ant = r[3]
        self.obp0, self.obp1 = r[4], r[5]
        self.wx = self.wx_ant = r[6]
        self.wy = r[7]
        self.ly = ppu.ly
        self.j_quadro = r[8]
        self.wly = r[9]

        self.tick = 80
        self.lx = 0
        self.estado = P_INICIAL
        self.f = F_BGWIN_TILE0
        self.descartar = 0
        self.descartados = 0

        self.bg = b""
        self.bgi = 0
        self.obj = []
        self.obji = 0

        self.enchimento_pendente = False
        self.empurrar_ok = False
        self.buscando_sprite = False
        self.bw_lx = 0
        self.bw_tile = 0
        self.bw_mapa = 0
        self.end_dados = 0
        self.baixo = 0
        self.alto = 0
        self.guardado = False
        self.g_baixo = 0
        self.g_alto = 0
        self.of_num = 0
        self.of_y = 0
        self.of_tile = 0
        self.of_attr = 0

        self.j_ativando = False
        self.j_ativa = False
        self.j_recem = False
        self.j_x = 0

        # `sprites` é um dicionário coluna → lista de (número na OAM, Y). A
        # lista é consumida do fim para o começo, como no hardware; por isso é
        # copiada aqui, já que a linha pode ser rodada de novo.
        self.sprites = {x: list(v) for x, v in sprites.items()}
        self.colunas = set(self.sprites)

        self.escritas = escritas
        self.ie = 0
        self.prox_escrita = escritas[0][0] if escritas else 1 << 30
        self.fim = 0

    # ==================================================================
    # Execução
    # ==================================================================
    def rodar(self):
        """Roda até o último pixel. Devolve o dot em que o modo 3 termina."""
        while not self.fim:
            t = self.tick
            if t >= self.prox_escrita:
                self._aplicar_escritas()
            if (self.enchimento_pendente and self.f == F_BGWIN_TILE0
                    and self.estado >= P_LX0 and self._bloco()):
                continue
            self._tick()
        return self.fim

    def _aplicar_escritas(self):
        """
        Aplica as escritas da CPU marcadas para este dot.

        A escrita vale a partir deste dot, mas os valores "anteriores" (`_ant`)
        só se atualizam no fim dele: durante um dot a PPU ainda enxerga o valor
        velho em alguns lugares, e é isso que produz os efeitos de 1 pixel que
        as ROMs da Mealybug medem.
        """
        esc = self.escritas
        i = self.ie
        while i < len(esc) and esc[i][0] <= self.tick:
            _, end, val = esc[i]
            if end == 0xFF40:
                self.lcdc = val
            elif end == 0xFF42:
                self.scy = val
            elif end == 0xFF43:
                self.scx = val
            elif end == 0xFF47:
                self.bgp = val
            elif end == 0xFF48:
                self.obp0 = val
            elif end == 0xFF49:
                self.obp1 = val
            elif end == 0xFF4A:
                self.wy = val
            elif end == 0xFF4B:
                self.wx = val
            i += 1
        self.ie = i
        self.prox_escrita = esc[i][0] if i < len(esc) else 1 << 30

    def _fim_do_tick(self):
        """O que acontece em todo dot depois do trabalho principal."""
        # A janela fica "armada" pelo resto do quadro se, em QUALQUER dot, ela
        # estiver ligada com LY == WY. Ver `PPU.janela_no_quadro`.
        if not self.j_quadro and (self.lcdc & 0x20) and self.ly == self.wy:
            self.j_quadro = True
        self.bgp_ant = self.bgp
        self.wx_ant = self.wx
        self.lcdc_ant = self.lcdc
        self.tick += 1

    # ------------------------------------------------------------------
    def _tick(self):
        """Um dot, simulado por inteiro."""
        e = self.estado
        if e == P_INICIAL:
            if self.tick == 82:
                # A primeira busca serve só para alinhar a rolagem fina: a fila
                # é enchida com 8 pixels que vão ser descartados de qualquer
                # jeito. O SCX é lido aqui, e não no dot 80.
                # [mealybug/m3_scx_low_3_bits]
                self.bg = b"\x00" * 8
                self.bgi = 0
                self.descartar = self.scx & 7
                if self.descartar:
                    self.descartados = 0
                    # Com SCX % 8 > 0, a janela pode ligar já aqui (WX = 0).
                    self._checar_janela()
                    self.estado = P_DESCARTE_WX0 if self.j_ativando else P_DESCARTE
                else:
                    self.estado = P_LX0
            self._fim_do_tick()
            return

        if e == P_DESCARTE:
            self._enchimento()
            if self._bg_pronto():
                self.bgi += 1
                self.descartados += 1
                if self.descartados == self.descartar:
                    self.estado = P_LX0
            self._buscador()
            self._empurrar()
            self._fim_do_tick()
            return

        if e == P_DESCARTE_WX0:
            # A janela em WX = 0 com rolagem fina liga com 1 dot de atraso.
            self._ativacao_pendente()
            self.estado = P_DESCARTE
            self._fim_do_tick()
            return

        self._ativacao_pendente()
        self._enchimento()
        avancou = False
        if self._bg_pronto():
            cor_bg = self.bg[self.bgi]
            self.bgi += 1
            lx = self.lx
            if self.obji < len(self.obj):
                px_obj = self.obj[self.obji]
                self.obji += 1
            else:
                px_obj = None

            if e == P_LX8:
                # No DMG a PPU enxerga o LCDC com 1 dot de atraso para os bits
                # de sprite e de fundo — exceto no primeiro pixel visível.
                # [mealybug/m3_lcdc_bg_en_change, m3_lcdc_obj_en_change]
                lcdc_ = self.lcdc if lx == 8 else self.lcdc_ant
                cor = -1
                if px_obj is not None and (lcdc_ & 0x02) and px_obj[0] and (
                        not (lcdc_ & 0x01) or cor_bg == 0 or not (px_obj[1] & 0x80)):
                    pal = self.obp1 if px_obj[1] & 0x10 else self.obp0
                    cor = (pal >> (px_obj[0] << 1)) & 3
                if cor < 0:
                    if lcdc_ & 0x01:
                        # Durante 1 dot depois de uma escrita no BGP, a PPU vê
                        # o valor velho e o novo combinados num OU.
                        # [mealybug/m3_bgp_change]
                        cor = ((self.bgp | self.bgp_ant) >> (cor_bg << 1)) & 3
                    else:
                        cor = 0
                if self.fb is not None:
                    self.fb[self.base + lx - 8] = cor

                if lx == 167:
                    # O último pixel: fim do modo 3.
                    self._consumir_coluna(lx)
                    self.lx = 168
                    self.fim = self.tick
                    self._fim_do_tick()
                    return
            elif lx == 7:
                self.estado = P_LX8

            avancou = True
            self._checar_janela()

        self._buscador()
        self._empurrar()
        if avancou:
            self._consumir_coluna(self.lx)
            self.lx += 1
        self._fim_do_tick()

    # ------------------------------------------------------------------
    def _consumir_coluna(self, lx):
        """Sprites desta coluna que não foram atendidos são esquecidos."""
        if lx in self.colunas:
            self.colunas.discard(lx)
            self.sprites[lx] = []

    def _bg_pronto(self):
        """A fila de fundo pode soltar um pixel neste dot?"""
        if self.bgi >= len(self.bg) or self.buscando_sprite:
            return False
        if self.lcdc & 0x02 and self.lx in self.colunas and self.sprites[self.lx]:
            return False
        return True

    def _obj_pronto(self):
        return bool(self.lcdc & 0x02 and self.lx in self.colunas and self.sprites[self.lx])

    def _enchimento(self):
        if self.enchimento_pendente:
            self.enchimento_pendente = False
            self.bg = TILE[(self.alto << 8) | self.baixo]
            self.bgi = 0

    def _ativacao_pendente(self):
        if self.j_ativando:
            # Liga a janela de fato: a fila de fundo é jogada fora e o buscador
            # recomeça, agora no mapa da janela.
            self.bg = b""
            self.bgi = 0
            self.j_ativa = True
            self.j_recem = True
            self.j_x = 0
            self.j_ativando = False
            self.f = F_BGWIN_TILE0

    def _checar_janela(self):
        """
        A janela deve começar neste pixel?

        Precisa estar armada no quadro, ligada no LCDC e o LX ter alcançado o
        WX. No DMG há um defeito a mais: se o bit da janela acabou de ser
        ligado, ela também dispara com LX = WX + 1, um pixel atrasada.
        [mealybug/m3_lcdc_win_en_change_multiple_wx]
        """
        if self.j_quadro and not self.j_ativa and self.lcdc & 0x20:
            wx = self.wx_ant
            if self.lx == wx or (self.lx == wx + 1 and not self.lcdc_ant & 0x20):
                self.j_ativando = True
                # O contador de linhas da janela anda a cada disparo — e não a
                # cada linha. Disparar duas vezes na mesma linha pula uma.
                self.wly = (self.wly + 1) & 0xFF
                self.empurrar_ok = False
                self.f = F_PARADO

    def _empurrar(self):
        """A etapa de empurrar do buscador, e o início das buscas de sprite."""
        if not self.empurrar_ok or self.buscando_sprite:
            return
        vazia = self.bgi >= len(self.bg)
        if vazia:
            # Defeito da janela: se ela já foi armada neste quadro e o empurrão
            # acontece exatamente com LX == WX, entra na fila um pixel 0 no
            # lugar do tile, e o tile espera mais 1 dot.
            if self.j_quadro and self.lx == self.wx and not self.j_recem:
                self.bg = b"\x00"
                self.bgi = 0
                return
            self.enchimento_pendente = True
            self.empurrar_ok = False
            self.f = F_BGWIN_TILE0
            # A busca de sprite é ignorada logo depois do primeiro tile da janela.
            if self.j_recem:
                self.j_recem = False
                return
        if self._obj_pronto():
            if not vazia:
                # O tile de fundo já buscado não é perdido: fica guardado para
                # depois do sprite.
                self.guardado = True
                self.g_baixo = self.baixo
                self.g_alto = self.alto
            self.buscando_sprite = True
            self.of_num, self.of_y = self.sprites[self.lx].pop()
            self.f = F_OBJ_TILE1     # a primeira etapa acontece neste mesmo dot

    # ------------------------------------------------------------------
    def _end_dados_bg(self, linha_tile):
        t = self.bw_tile
        if self.lcdc & 0x10:
            return (t << 4) + (linha_tile << 1)
        return 0x1000 + (((t ^ 0x80) - 0x80) << 4) + (linha_tile << 1)

    def _end_dados_obj(self):
        alto = self.lcdc & 0x04
        mascara = 15 if alto else 7
        y = (self.ly - ((self.of_y - 16) & 0xFF)) & mascara
        if self.of_attr & 0x40:
            y ^= mascara
        tile = self.of_tile & 0xFE if alto else self.of_tile
        return (tile << 4) + (y << 1)

    def _buscador(self):
        """Uma etapa do buscador."""
        f = self.f
        vram = self.vram
        lcdc = self.lcdc

        if f == F_PARADO:
            return

        if f == F_BGWIN_TILE0:
            if self.j_ativa:
                if lcdc & 0x20:
                    f = F_JN_TILE0
                else:
                    # A janela foi desligada: volta ao fundo.
                    self.j_ativa = False
            if f == F_BGWIN_TILE0:
                self._bg_tile0()
                return

        if F_JN_TILE0 <= f <= F_JN_ALTO0 and not lcdc & 0x20:
            # Janela desligada no meio da busca: a etapa equivalente do fundo
            # roda no lugar.
            f = f - F_JN_TILE0 + F_BGWIN_TILE0
            if f == F_BGWIN_TILE0:
                self._bg_tile0()
                return

        if f == F_BG_TILE1:
            self.f = F_BG_BAIXO0
        elif f == F_BG_BAIXO0:
            # O endereço dos dados é calculado na hora de cada leitura, com o
            # SCY e o LCDC daquele dot. Mudá-los entre as duas leituras mistura
            # tiles. [mealybug/m3_scy_change, m3_lcdc_tile_sel_change]
            self.end_dados = self._end_dados_bg((self.ly + self.scy) & 7)
            self.baixo = vram[self.end_dados]
            self.f = F_BG_BAIXO1
        elif f == F_BG_BAIXO1:
            self.f = F_BG_ALTO0
        elif f == F_BG_ALTO0:
            self.end_dados = self._end_dados_bg((self.ly + self.scy) & 7)
            self.alto = vram[self.end_dados + 1]
            self.f = F_BG_ALTO1
        elif f == F_BG_ALTO1 or f == F_JN_ALTO1:
            # O contador de tiles do fundo só anda aqui; a primeira busca da
            # janela não o faz andar.
            if not self.j_recem:
                self.bw_lx += 8
            self.f = F_PARADO
            self.empurrar_ok = True
        elif f == F_JN_TILE0:
            base = 0x1C00 if lcdc & 0x40 else 0x1800
            self.bw_mapa = base + ((self.wly >> 3) << 5) + (self.j_x & 31)
            self.j_x += 1
            self.bw_tile = vram[self.bw_mapa]
            self.f = F_JN_TILE1
        elif f == F_JN_TILE1:
            self.f = F_JN_BAIXO0
        elif f == F_JN_BAIXO0:
            self.end_dados = self._end_dados_bg(self.wly & 7)
            self.baixo = vram[self.end_dados]
            self.f = F_JN_BAIXO1
        elif f == F_JN_BAIXO1:
            self.f = F_JN_ALTO0
        elif f == F_JN_ALTO0:
            self.end_dados = self._end_dados_bg(self.wly & 7)
            self.alto = vram[self.end_dados + 1]
            self.f = F_JN_ALTO1
        elif f == F_OBJ_TILE0:
            self.f = F_OBJ_TILE1
        elif f == F_OBJ_TILE1:
            n = self.of_num << 2
            self.of_tile = self.oam[n + 2]
            self.of_attr = self.oam[n + 3] & 0xF0
            self.f = F_OBJ_BAIXO0
        elif f == F_OBJ_BAIXO0:
            self.f = F_OBJ_BAIXO1
        elif f == F_OBJ_BAIXO1:
            # O tamanho do sprite também é lido na hora de cada leitura.
            # [mealybug/m3_lcdc_obj_size_change]
            self.baixo = vram[self._end_dados_obj()]
            self.f = F_OBJ_ALTO0
        elif f == F_OBJ_ALTO0:
            self.f = F_OBJ_ALTO1
        elif f == F_OBJ_ALTO1:
            self.alto = vram[self._end_dados_obj() + 1]
            self._misturar_sprite()

    def _bg_tile0(self):
        lcdc = self.lcdc
        base = 0x1C00 if lcdc & 0x08 else 0x1800
        y = (self.ly + self.scy) & 0xFF
        self.bw_mapa = base + ((y >> 3) << 5) + (((self.bw_lx + self.scx) >> 3) & 31)
        self.bw_tile = self.vram[self.bw_mapa]
        self.f = F_BG_TILE1

    def _misturar_sprite(self):
        """
        Junta os 8 pixels do sprite buscado à fila de sprites.

        Onde a fila já tem pixel, o novo só entra se o antigo for transparente
        — ou, empatados na coluna, se o novo vier antes na OAM. É isso que faz
        o sprite de menor X ganhar no DMG: ele foi buscado primeiro.
        """
        tab = TILE_ESPELHADO if self.of_attr & 0x20 else TILE
        cores = tab[(self.alto << 8) | self.baixo]
        attr = self.of_attr
        num = self.of_num
        lx = self.lx
        fila = self.obj[self.obji:]
        for i in range(len(fila)):
            c = cores[i]
            if c:
                velho = fila[i]
                if not velho[0] or (velho[3] == lx and num < velho[2]):
                    fila[i] = (c, attr, num, lx)
        for i in range(len(fila), 8):
            fila.append((cores[i], attr, num, lx))
        self.obj = fila
        self.obji = 0

        if self._obj_pronto():
            self.of_num, self.of_y = self.sprites[self.lx].pop()
            self.f = F_OBJ_TILE0
        else:
            if self.guardado:
                self.baixo = self.g_baixo
                self.alto = self.g_alto
                self.guardado = False
            self.buscando_sprite = False
            self.f = F_PARADO

    # ==================================================================
    # O atalho: 8 dots de uma vez
    # ==================================================================
    def _bloco(self):
        """
        Avança 8 dots de uma vez, se nada de especial for acontecer neles.

        Chamado no início de um dot em que a fila vai ser enchida e o buscador
        está no começo de uma busca — o estado estável da linha. Nos 8 dots
        seguintes, sem interferência, acontece sempre a mesma coisa: os 8 pixels
        saem, o buscador busca o próximo tile em 6 dots, e no oitavo a fila
        esvazia e o tile é empurrado.

        As condições abaixo são exatamente as que poderiam quebrar esse padrão.
        Se qualquer uma ocorrer, devolve False e a simulação segue dot a dot.
        """
        t = self.tick
        lx = self.lx
        if t + 7 >= self.prox_escrita or lx + 7 > 167:
            return False
        if self.buscando_sprite or self.j_ativando or self.j_recem:
            return False
        lcdc = self.lcdc
        if lcdc != self.lcdc_ant or self.bgp != self.bgp_ant or self.wx != self.wx_ant:
            return False
        # Sprites esperando em alguma das 8 colunas.
        if lcdc & 0x02 and self.colunas:
            for x in self.colunas:
                if lx <= x <= lx + 7 and self.sprites[x]:
                    return False
        wx = self.wx
        janela_ligada = lcdc & 0x20
        if not self.j_quadro and janela_ligada and self.ly == self.wy:
            return False            # a janela vai ser armada neste dot
        if self.j_quadro:
            # A janela vai disparar aqui, ou o defeito do pixel 0 no empurrão.
            if not self.j_ativa and janela_ligada and lx <= wx <= lx + 7:
                return False
            if lx + 7 == wx:
                return False

        # --- O padrão estável, sem surpresas ---
        # Dot 0: enche a fila; o buscador lê o número do tile.
        pixels = TILE[(self.alto << 8) | self.baixo]
        if self.j_ativa and not janela_ligada:
            self.j_ativa = False
        vram = self.vram
        if self.j_ativa:
            base = 0x1C00 if lcdc & 0x40 else 0x1800
            self.bw_mapa = base + ((self.wly >> 3) << 5) + (self.j_x & 31)
            self.j_x += 1
            linha_tile = self.wly & 7
        else:
            base = 0x1C00 if lcdc & 0x08 else 0x1800
            y = (self.ly + self.scy) & 0xFF
            self.bw_mapa = base + ((y >> 3) << 5) + (((self.bw_lx + self.scx) >> 3) & 31)
            linha_tile = (self.ly + self.scy) & 7
        self.bw_tile = vram[self.bw_mapa]
        # Dots 2 e 4: os dois bytes do tile.
        self.end_dados = self._end_dados_bg(linha_tile)
        self.baixo = vram[self.end_dados]
        self.alto = vram[self.end_dados + 1]
        # Dot 5: o contador de tiles anda.
        self.bw_lx += 8

        # Os 8 pixels vão para a tela, misturados com a fila de sprites se
        # houver sobra de um sprite anterior.
        fb = self.fb
        if fb is not None:
            inicio = 8 - lx if lx < 8 else 0
            if self.obji < len(self.obj):
                bgp = self.bgp
                obp0 = self.obp0
                obp1 = self.obp1
                base_fb = self.base + lx - 8
                for k in range(8):
                    cor_bg = pixels[k]
                    px = None
                    if self.obji < len(self.obj):
                        px = self.obj[self.obji]
                        self.obji += 1
                    if k < inicio:
                        continue
                    cor = -1
                    if px is not None and (lcdc & 0x02) and px[0] and (
                            not (lcdc & 0x01) or cor_bg == 0 or not (px[1] & 0x80)):
                        pal = obp1 if px[1] & 0x10 else obp0
                        cor = (pal >> (px[0] << 1)) & 3
                    if cor < 0:
                        cor = ((bgp >> (cor_bg << 1)) & 3) if lcdc & 0x01 else 0
                    fb[base_fb + k] = cor
            else:
                b = self.base + lx - 8
                if lcdc & 0x01:
                    trad = TRADUCAO[self.bgp]
                    if inicio:
                        fb[b + inicio:b + 8] = pixels[inicio:].translate(trad)
                    else:
                        fb[b:b + 8] = pixels.translate(trad)
                else:
                    fb[b + inicio:b + 8] = bytes(8 - inicio)
        elif self.obji < len(self.obj):
            self.obji = min(len(self.obj), self.obji + 8)

        self.bg = b""
        self.bgi = 0
        if lx < 8 and lx + 8 > 7:
            self.estado = P_LX8
        self.lx = lx + 8
        if self.lx == 168:
            # O último pixel saiu no oitavo dot do bloco.
            self.fim = t + 7
            self.tick = t + 8
            return True
        # Dot 7: a fila esvaziou e o tile novo é empurrado.
        self.enchimento_pendente = True
        self.empurrar_ok = False
        self.f = F_BGWIN_TILE0
        self.tick = t + 8
        return True


# Uma tabela de tradução por valor de paleta, para aplicar a paleta em 8 pixels
# de uma vez com `bytes.translate`. Ver o comentário em `ppu.py`.
def _tabela(p):
    t = bytearray(256)
    for c in range(4):
        t[c] = (p >> (c * 2)) & 3
    return bytes(t)


TRADUCAO = tuple(_tabela(p) for p in range(256))


def sprites_da_linha(oam, ly, alto):
    """
    A busca da OAM: os até 10 sprites que cruzam esta linha, por coluna.

    Um sprite com X >= 168 conta para o limite de 10 mas não é desenhado — ele
    está fora da tela pela direita.
    """
    altura = 16 if alto else 8
    por_coluna = {}
    achados = 0
    for i in range(40):
        y = oam[i << 2]
        sy = y - 16
        if sy <= ly < sy + altura:
            x = oam[(i << 2) + 1]
            if x < 168:
                por_coluna.setdefault(x, []).append((i, y))
            achados += 1
            if achados == 10:
                break
    return por_coluna
