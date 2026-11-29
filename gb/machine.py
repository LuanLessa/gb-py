"""
O barramento — a placa em que todos os chips estão soldados.

A CPU sabe fazer conta e sabe pedir "me dê o byte do endereço 0x8000". O que
ela não sabe é QUEM responde por esse endereço. Descobrir isso é trabalho deste
arquivo, e é a primeira das duas coisas que ele faz.

    1. DECODIFICAR ENDEREÇOS
       0x0100 é ROM do cartucho, 0x8000 é memória de vídeo, 0xFF07 é o
       registrador de controle do timer. São faixas fixas, definidas quando o
       console foi projetado, e `bus_read` e `bus_write` são o mapa.

    2. DISTRIBUIR O TEMPO
       Cada M-cycle que a CPU consome é repassado ao timer, à PPU, ao DMA, ao
       som e à porta serial. Todos avançam juntos, de 4 em 4 T-cycles, no meio
       da execução de cada instrução.

O segundo ponto é o que dá a precisão do emulador. Nada roda "em lote" no fim
do quadro: quando uma instrução lê três bytes da memória, o mundo avança três
vezes durante essa instrução, e a PPU pode muito bem mudar de estado entre a
primeira e a segunda leitura — como no hardware.

Avançar de 4 em 4, porém, não obriga a CALCULAR de 4 em 4. Quase sempre nenhum
periférico tem nada a fazer naquele M-cycle além de contar, e o momento em que
algum vai ter é previsível. Então eles ficam parados, com o tempo anotado, e só
são trazidos para o presente quando alguém olha para eles ou quando esse
momento chega (ver `tick4`). O resultado é o mesmo, conferido quadro a quadro
contra a versão que fazia tudo a cada M-cycle; o custo, uma fração.


O MAPA DE MEMÓRIA
-----------------

Os 65.536 endereços que a CPU enxerga não são todos memória. Boa parte é
fiação: escrever num endereço específico liga o som, muda a paleta ou dispara
uma cópia. O mapa completo:

    0000-3FFF   ROM, banco fixo         o começo do cartucho, sempre visível
    4000-7FFF   ROM, banco trocável     o resto, uma fatia por vez
    8000-9FFF   VRAM                    os desenhos e o mapa da tela
    A000-BFFF   RAM do cartucho         o save, quando o cartucho tem pilha
    C000-DFFF   WRAM                    os 8 KB de memória do console
    E000-FDFF   eco da WRAM             a mesma memória, num segundo endereço
    FE00-FE9F   OAM                     a tabela dos 40 sprites
    FEA0-FEFF   proibida                não existe; o chip responde esquisito
    FF00-FF7F   registradores           os controles de todo o hardware
    FF80-FFFE   HRAM                    127 bytes de memória rápida
    FFFF        IE                      quais interrupções o jogo quer

Duas faixas merecem explicação.

O ECO da WRAM (E000-FDFF) devolve exatamente os mesmos bytes de C000-DDFF. Não
foi decisão de projeto: o chip simplesmente não conferia todos os bits do
endereço, e a memória acabou aparecendo duas vezes. A Nintendo mandava não usar,
mas alguns jogos usam mesmo assim, e um emulador tem de reproduzir.

A HRAM (FF80-FFFE) é memória de verdade, dentro do processador. Ela existe por
causa do DMA: durante uma cópia automática de sprites, a CPU perde o acesso à
memória externa e só consegue executar código que esteja aqui. Todo jogo tem uma
rotininha copiada para a HRAM só para esperar o DMA terminar.
"""

from .cpu import CPU
from .timer import Timer
from .ppu import PPU
from .ppu import (SEM_EVENTO as _SEM_EVENTO, E_MODO3, E_PIXELS, E_HBLANK,
                  E_HBLANK_L0_A, E_HBLANK_L0_B, E_IRQ_OAM, E_LY, DOT_DO_EVENTO)

# Os eventos de uma linha visível que vêm ANTES de o LY mudar. Enquanto o
# próximo evento for um destes, o LY ainda é o da linha atual.
_EVENTOS_ANTES_DO_LY = frozenset((E_MODO3, E_PIXELS, E_HBLANK, E_HBLANK_L0_A,
                                  E_HBLANK_L0_B, E_IRQ_OAM))

# Os mesmos, mais o próprio E_LY ainda por vir: com um destes pela frente, o LY
# não muda antes do dot do E_LY desta linha.
_LY_AINDA_NAO_MUDOU = _EVENTOS_ANTES_DO_LY | {E_LY}
_DOT_DO_LY = DOT_DO_EVENTO[E_LY]
from .dma import DMA
from .apu import APU
from .serial import Serial
from .joypad import Joypad

# O valor do contador interno do timer no instante em que a ROM de boot entrega
# o controle ao jogo. O byte alto é o que o jogo lê em FF04, e vale 0xAB num
# DMG — a Pan Docs documenta esse número, medido em hardware.
#
# Os 8 bits de BAIXO não estão documentados em lugar nenhum, porque nenhum
# programa consegue lê-los diretamente. Mas eles importam: o teste `boot_div`
# da Mooneye lê o DIV seis vezes, espaçadas de modo a cair exatamente antes e
# depois de cada incremento, e só um valor faz as seis leituras baterem.
#
# Uma versão anterior varreu os 256 candidatos e não achou nenhum — e concluiu,
# errado, que o problema era o valor. Não era: a CPU despachava interrupções
# com 1 M-cycle de diferença do hardware, e isso deslocava a fase de tudo o que
# vinha antes do teste. Corrigido o despacho (ver `CPU.step`), um rastro das
# seis leituras mostrou o contador 4 T-cycles adiantado.
DIV_POS_BOOT = 0xABC8


class Machine:
    def __init__(self, cart):
        self.cart = cart
        self.wram = bytearray(0x2000)   # 8 KB de memória do console (C000-DFFF)
        self.hram = bytearray(0x7F)     # 127 bytes dentro da CPU (FF80-FFFE)
        self.ie = 0                     # FFFF — quais interrupções interessam
        self.if_ = 0xE1                 # FF0F — quais estão pedindo atenção
        self.cycles = 0                 # T-cycles desde que o console ligou

        # Cada periférico recebe o barramento na construção, e não o contrário.
        # É por essa referência que eles pedem interrupção: a PPU, ao terminar
        # um quadro, escreve num bit de `self.if_` e a CPU descobre sozinha.
        self.timer = Timer(self)
        self.ppu = PPU(self)
        self.dma = DMA(self)
        self.apu = APU(self)
        self.serial = Serial(self)
        self.joypad = Joypad(self)

        self.cpu = CPU(self)

        # Atalhos para o caminho quente. Ler `self.cart.rom` custa dois acessos
        # a atributo; ler `self.rom` custa um. Parece exagero até lembrar que
        # toda busca de instrução passa por aqui, milhões de vezes por segundo.
        self.rom = cart.rom
        self.rom_len = len(cart.rom)
        self.mbc = cart.mbc

        self._boot_rom_ativa = False

        # Fica verdadeiro quando a CPU escreve em qualquer lugar, ou lê algo
        # que muda sozinho com o tempo (registradores, VRAM, OAM, RAM do
        # cartucho). Quem detecta laços de espera o zera e confere depois. Ver
        # `CPU.laco_para_tras`.
        self.sujo = True

        # O valor do LY lido desde a última vez que `sujo` foi zerado, ou -1.
        # O LY é a exceção entre os registradores: ele muda sozinho, mas só em
        # instantes conhecidos, então ler o LY não suja. Ver `_ly_parado`.
        self.ly_lido = -1

        # Até onde `rodar_frame` deixa o tempo andar. Fora dele, sem limite.
        self.limite_ciclos = 1 << 62

        # O relógio preguiçoso (ver `tick4`). `sinc` é o instante até onde os
        # periféricos já foram avançados; `prox`, o primeiro M-cycle em que
        # algum deles precisa de atenção de verdade.
        self.sinc = 0
        self.prox = 0

    # ==================================================================
    # Distribuição do tempo
    # ==================================================================
    def tick4(self):
        """
        Avança o console inteiro em exatamente 1 M-cycle — de forma preguiçosa.

        Este é o método mais chamado do emulador: todo acesso da CPU à memória
        passa por ele, quase um milhão de vezes por segundo emulado. E, na
        imensa maioria dessas vezes, nenhum periférico faz nada de interessante:
        o contador do timer soma 4, o dot da PPU soma 4, o som acumula tempo.

        Então ele não faz nem isso. Só anda o relógio e compara com `prox`, o
        primeiro instante em que algum periférico vai precisar de atenção — um
        evento de vídeo, o estouro do TIMA, a batida do frame sequencer. Esse
        instante é calculado com antecedência por `_livre`, a mesma conta que o
        avanço em bloco usa.

        Os periféricos ficam "atrasados", parados em `sinc`, e só são trazidos
        para o presente (`sincronizar`) quando alguém vai olhar para eles: a CPU
        lendo ou escrevendo um registrador, a VRAM ou a OAM. Como até `prox`
        nada acontece que não seja contar, adiantá-los de uma vez dá o MESMO
        estado que adiantá-los de 4 em 4 — o avanço em bloco garante isso, e o
        estado inteiro do console é conferido quadro a quadro contra a versão
        que andava M-cycle por M-cycle.
        """
        c = self.cycles + 4
        self.cycles = c
        if c >= self.prox:
            self._tick_lento()

    def _tick_lento(self):
        """O M-cycle em que algum periférico precisa do passo completo."""
        c = self.cycles
        atraso = c - 4 - self.sinc
        if atraso:
            self._avancar_livre(atraso)
        self._passo_completo()
        self.sinc = c
        self.prox = c + self._livre(1 << 30) + 4

    def sincronizar(self):
        """
        Traz os periféricos para o instante atual da CPU.

        Obrigatório antes de qualquer coisa que leia ou altere o estado deles.
        Não muda `prox`: o adiantamento é exatamente o previsto.
        """
        atraso = self.cycles - self.sinc
        if atraso:
            self._avancar_livre(atraso)
            self.sinc = self.cycles

    def _reprogramar(self):
        """
        Recalcula `prox` depois de algo que pode ter adiantado o próximo
        evento — uma escrita num registrador que liga o timer, muda a STAT,
        dispara o DMA. Só vale com os periféricos sincronizados.
        """
        self.prox = self.sinc + self._livre(1 << 30) + 4

    def _passo_completo(self):
        """
        O M-cycle completo de todos os periféricos, o antigo corpo do `tick4`.

        Este é o método mais chamado do emulador — mais de um milhão de vezes
        por segundo emulado. É o único lugar do projeto onde a legibilidade
        cedeu espaço para a velocidade, e vale explicar o porquê antes de o
        código assustar.

        O jeito natural de escrever isto seriam quatro chamadas: `timer.step()`,
        `ppu.step()`, `apu.step()`, `serial.step()`. Some cinco milhões de
        chamadas de função por segundo emulado — e em Python cada chamada custa
        mais do que o trabalho que ela faz. Somar 4 num contador e comparar com
        um limite é barato; entrar e sair de uma função, não.

        A solução foi copiar para cá o CAMINHO COMUM de cada periférico: aquele
        em que nada de interessante acontece e só o contador anda. Quando algo
        realmente acontece — um estouro, um evento de vídeo —, o código chama o
        método do módulo, que continua sendo o dono da lógica de verdade.

        Cada bloco abaixo tem, portanto, um gêmeo documentado no seu arquivo. O
        lugar de entender o timer é `timer.py`; aqui está só o atalho.
        """
        # --- Timer ---
        # Caminho comum: o contador anda e o detector de borda é reavaliado.
        # Caminho raro: um estouro do TIMA está em curso, e aí a lógica
        # completa de `Timer.step` é necessária.
        t = self.timer
        if t.recarga_pendente or t.recarregando:
            t.step()
        else:
            c = (t.contador + 4) & 0xFFFF
            t.contador = c
            if t.habilitado:
                novo = (c >> t.bit_sel) & 1 == 1
                if t.sinal and not novo:
                    t._incrementar_tima()
                t.sinal = novo

        # --- DMA ---
        # Só faz alguma coisa quando há uma cópia em andamento, o que é raro:
        # 160 M-cycles por quadro, contra os 17.556 do quadro inteiro.
        if self.dma.ativo or self.dma.atraso:
            self.dma.step()

        # --- PPU ---
        # O vídeo avança em "dots", que são T-cycles. Em vez de decidir a cada
        # passo em qual modo ela está, a PPU calcula com antecedência o instante
        # do PRÓXIMO evento; aqui basta comparar dois números.
        p = self.ppu
        if p.ligado:
            d = p.dot + 4
            p.dot = d
            if d >= p.proximo_evento:
                p._processar_evento()

        # --- Som ---
        # O detalhe curioso: o relógio interno do som é derivado do bit 12 do
        # contador do timer. Não é coincidência nem gambiarra do emulador — no
        # chip real os dois compartilham o mesmo divisor, e é por isso que
        # escrever no DIV pode alterar o andamento do som de um jogo.
        a = self.apu
        if a.ligada:
            bit = (t.contador & 0x1000) != 0
            if a._div_bit_anterior and not bit:
                a.sincronizar()
                a._avancar_fs()
            a._div_bit_anterior = bit
            a._pendente += 4
            if a.audio_ativo:
                # As amostras também ficam para depois. Ver
                # `APU._gerar_amostras`.
                a._sem_amostra += 4

        # --- Porta serial ---
        if self.serial.transferindo:
            self.serial.step()

    # ==================================================================
    # Avanço em bloco
    # ==================================================================
    #
    # O `tick4` acima é exato, mas custa um punhado de operações por M-cycle,
    # mesmo quando nada acontece. E na maior parte do tempo nada acontece: um
    # jogo típico passa a maior parte do quadro esperando o V-Blank, dormindo em
    # HALT ou perguntando num laço se ele já chegou. Pokémon passa 93% dos
    # passos da CPU em HALT; Tetris, 82% num laço de três instruções.
    #
    # Nesse tempo, cada periférico só faz contas triviais: o contador do timer
    # soma 4, a PPU soma 4 ao dot, o som acumula tempo. As coisas que exigem
    # atenção — um evento de vídeo, o estouro do TIMA, a batida do frame
    # sequencer, a borda do relógio da serial — acontecem em instantes que dá
    # para CALCULAR de antemão. Até o primeiro deles, avançar N M-cycles de uma
    # vez dá exatamente o mesmo estado que N chamadas ao `tick4`; no instante em
    # si, o `tick4` normal assume.
    #
    # A consequência que importa: dentro de um bloco nenhum periférico pede
    # interrupção. Quem espera uma interrupção pode saltar de bloco em bloco.

    def _livre(self, maximo):
        """
        Quantos T-cycles (múltiplo de 4) dá para avançar em bloco agora.

        Devolve 0 quando o próximo M-cycle precisa do `tick4` completo.
        """
        n = maximo
        t = self.timer
        if t.recarga_pendente or t.recarregando:
            return 0
        d = self.dma
        if d.ativo or d.atraso:
            return 0
        c = t.contador
        if t.habilitado:
            if t.sinal != (((c >> t.bit_sel) & 1) == 1):
                return 0
            # O TIMA sobe a cada vez que o contador cruza um múltiplo de P. O
            # bloco pode atravessar quantas dessas bordas quiser, desde que
            # pare antes da que estoura.
            periodo = 2 << t.bit_sel
            primeira = periodo - (c & (periodo - 1))
            lim = primeira + (255 - t.tima) * periodo - 4
            if lim < n:
                n = lim
        p = self.ppu
        if p.ligado:
            lim = p.proximo_evento - p.dot - 1
            if lim < n:
                n = lim
        a = self.apu
        if a.ligada:
            if a._div_bit_anterior != ((c & 0x1000) != 0):
                return 0
            # O frame sequencer bate quando o bit 12 do contador cai.
            lim = 0x2000 - (c & 0x1FFF) - 4
            if lim < n:
                n = lim
        s = self.serial
        if s.transferindo:
            if s.bit_anterior != ((c >> 8) & 1):
                return 0
            lim = 0x200 - (c & 0x1FF) - 4
            if lim < n:
                n = lim
        return n & ~3 if n > 0 else 0

    def _avancar_livre(self, n):
        """
        Avança `n` T-cycles de uma vez. Só é válido com `n <= self._livre(...)`.

        O resultado é idêntico ao de `n // 4` passos completos. Só mexe nos
        periféricos: quem anda o relógio (`cycles`) é quem chama.
        """
        t = self.timer
        c = t.contador
        novo = (c + n) & 0xFFFF
        if t.habilitado:
            periodo = 2 << t.bit_sel
            t.tima += (c + n) // periodo - c // periodo
            t.sinal = ((novo >> t.bit_sel) & 1) == 1
        t.contador = novo
        p = self.ppu
        if p.ligado:
            p.dot += n
        a = self.apu
        if a.ligada:
            a._div_bit_anterior = (novo & 0x1000) != 0
            a._pendente += n
            if a.audio_ativo:
                a._sem_amostra += n
        s = self.serial
        if s.transferindo:
            s.bit_anterior = (novo >> 8) & 1

    def horizonte(self, sem_interrupcoes=False):
        """
        Quantos T-cycles faltam, no mínimo, até algum periférico poder pedir
        uma interrupção — ou até o quadro acabar.

        É uma estimativa conservadora: pode responder antes da hora, nunca
        depois. Responder antes só faz o laço de espera ser pulado em pedaços
        menores; responder depois mudaria o instante de uma interrupção.

        Com `sem_interrupcoes`, quem pergunta garante que a CPU está com as
        interrupções desligadas (IME = 0) e que vai continuar assim no trecho
        pulado. Aí nenhum pedido, já feito ou por vir, muda o que ela faz, e só
        o fim do quadro limita o pulo.
        """
        self.sincronizar()
        h = self.limite_ciclos - self.cycles
        if h < (1 << 61) and self.ppu.frame_pronto:
            # Dentro de `rodar_frame`, com o quadro já pronto: ele termina ao
            # fim desta instrução, e nenhum tempo pode ser pulado.
            return 0
        d = self.dma
        if d.ativo or d.atraso:
            return 0
        if sem_interrupcoes:
            p = self.ppu
            if p.ligado:
                if p.evento in _EVENTOS_ANTES_DO_LY and p.ly < 144:
                    fim = (143 - p.ly) * 456 + (456 - p.dot)
                else:
                    fim = p.proximo_evento - p.dot
                if fim < h:
                    h = fim
            return h
        if self.ie & self.if_ & 0x1F:
            # Uma interrupção já está pedida: ela pode ser atendida na próxima
            # busca de opcode.
            return 0
        # Um pedido só importa se o IE deixar passar: com o bit desligado, ele
        # fica parado no IF, e a CPU só o veria lendo o IF ou mexendo no IE —
        # o que suja a volta. Então só as fontes habilitadas limitam o pulo.
        ie = self.ie
        t = self.timer
        if t.recarga_pendente or t.recarregando:
            return 0
        c = t.contador
        if t.habilitado and ie & 0x04:
            periodo = 2 << t.bit_sel
            estouro = periodo - (c & (periodo - 1)) + (255 - t.tima) * periodo
            if estouro < h:
                h = estouro
        if self.serial.transferindo and ie & 0x08:
            borda = 0x200 - (c & 0x1FF)
            if borda < h:
                h = borda
        p = self.ppu
        if p.ligado:
            ate_evento = p.proximo_evento - p.dot
            linha_normal = p.evento in _EVENTOS_ANTES_DO_LY and p.ly < 144
            fontes = (p.stat & 0x78) if ie & 0x02 else 0
            if (fontes & 0x38) or p.irq_em != _SEM_EVENTO or p.adiado \
                    or not linha_normal:
                # Com uma fonte de STAT ligada por modo, qualquer evento pode
                # pedir.
                if ate_evento < h:
                    h = ate_evento
            else:
                # Sem elas, só o V-Blank pede — e ele também é o fim do quadro.
                # Ele sai no fim da linha em que o LY vira 144.
                vblank = (143 - p.ly) * 456 + (456 - p.dot)
                if vblank < h:
                    h = vblank
                if fontes:
                    # Só a fonte LY=LYC. Ela só pode subir quando a comparação
                    # passa a valer, e isso acontece nos eventos do fim da linha
                    # LYC - 1 (o E_IRQ_OAM já olha a linha seguinte) ou dentro
                    # da própria linha LYC. Antes da linha LYC - 1, nada pede;
                    # depois da LYC, só no quadro seguinte, já além do V-Blank.
                    # Muitos jogos dividem a tela assim — o placar do Zelda é
                    # uma interrupção de LYC —, e sem isto o laço de espera
                    # seria pulado evento a evento, centenas de vezes por quadro.
                    ly = p.ly
                    lyc = p.lyc
                    if ly < lyc - 1:
                        d = (lyc - 1 - ly) * 456 - p.dot
                        if d < h:
                            h = d
                    elif ly <= lyc:
                        if ate_evento < h:
                            h = ate_evento
        return h

    def pular_laco(self, periodo):
        """
        Pula voltas inteiras de um laço de espera, avançando só o tempo.

        Quem chama garante que cada volta é idêntica à anterior e não toca em
        nada que mude sozinho. Então a CPU só pode sair do laço quando uma
        interrupção chegar — e nenhuma chega antes do `horizonte`. Todas as
        voltas que cabem antes dele podem ser trocadas por tempo corrido, sem
        executar uma única instrução.
        """
        h = self.horizonte()
        if self.ly_lido >= 0:
            ly = self._ly_parado()
            if ly < h:
                h = ly
        voltas = (h - 4) // periodo
        if voltas > 0:
            self.avancar(voltas * periodo)

    def _ly_parado(self):
        """
        Por quantos T-cycles, a partir de agora, o LY ainda lê `ly_lido`.

        O caso que isto resolve é o laço que espera uma linha da tela:

            espera: ldh a,(LY)
                    cp b
                    jr nz, espera

        Ele lê um registrador, e um registrador pode mudar sozinho. Mas o LY só
        muda em dois eventos da PPU — o E_LY, no dot 453 de cada linha, e o
        E_153_LY0 —, então dá para saber até quando cada leitura vai dar o
        mesmo valor que a última. Até lá, a volta é tão idêntica quanto a de um
        laço que só lê a WRAM. Pokémon passa quadros inteiros num laço assim, a
        duas mil voltas por quadro.

        A resposta é conservadora: fora de uma linha comum, ou se o LY já não é
        o que foi lido, é zero.
        """
        p = self.ppu
        if not p.ligado:
            # Com a tela desligada o LY fica em 0 até alguém escrever no LCDC.
            return 1 << 62 if self.ly_lido == p.ly else 0
        if p.ly != self.ly_lido or p.ly > 152:
            return 0
        if p.evento not in _LY_AINDA_NAO_MUDOU:
            return 0
        d = _DOT_DO_LY - p.dot
        return d if d > 0 else 0

    def avancar(self, n):
        """
        Avança `n` T-cycles, em blocos onde der e com o `tick4` onde precisar.

        Equivale a `n // 4` chamadas ao `tick4`.
        """
        fim = self.cycles + n
        tick4 = self.tick4
        while self.cycles < fim:
            # Até `prox - 4` nenhum periférico precisa de nada: basta andar o
            # relógio. Eles alcançam o presente quando alguém olhar.
            alvo = self.prox - 4
            if alvo > fim:
                alvo = fim
            if alvo > self.cycles:
                self.cycles = alvo
            else:
                tick4()

    def tick(self, t):
        """
        Avança `t` T-cycles. O valor é sempre múltiplo de 4.

        O relógio de tempo real do MBC3 é atualizado aqui, e não dentro do
        `tick4`, porque ele conta segundos de verdade: não faria diferença
        alguma consultá-lo um M-cycle antes ou depois.
        """
        self.sincronizar()
        self._reprogramar()
        for _ in range(t >> 2):
            self.tick4()
        self.sincronizar()

        if self.cart.tem_rtc:
            self.cart.tick(t)

    # ==================================================================
    # Leitura
    # ==================================================================
    def bus_read(self, addr):
        """
        Devolve o byte de um endereço, seja ele memória ou hardware.

        A ordem dos testes não é a ordem do mapa de memória: é a ordem da
        frequência. A ROM vem primeiro porque toda busca de instrução passa por
        aqui, e adiar esse teste custaria comparações inúteis milhões de vezes
        por segundo.
        """
        # Durante uma cópia automática de sprites, a CPU perde o barramento que
        # o DMA está usando e lê o byte que passa por ele. Os registradores e a
        # HRAM ficam de fora por serem internos ao chip — e é exatamente por
        # isso que a rotina de espera do DMA precisa rodar da HRAM. Ver
        # `DMA.conflito`.
        if self.dma.ativo and addr < 0xFF00:
            if addr >= 0xFE00:
                self.sujo = True
                return 0xFF
            if self.dma.conflito(addr):
                self.sujo = True
                return self.dma.valor

        # Leitura da ROM, sem intermediários. O cartucho mantém `off0` e `off1`
        # atualizados com o deslocamento de cada banco, então isto é uma soma e
        # um acesso a `bytearray` — e não duas chamadas de método por byte.
        if addr < 0x8000:
            mbc = self.mbc
            i = addr + (mbc.off0 if addr < 0x4000 else mbc.off1)
            return self.rom[i] if i < self.rom_len else 0xFF

        # `addr >> 12` descarta os 12 bits de baixo e sobra o dígito
        # hexadecimal mais alto do endereço — que é justamente o que separa as
        # faixas do mapa. 0x8000 e 0x9FFF dão ambos 8 e 9, a faixa da VRAM.
        top = addr >> 12
        if top <= 9:
            self.sujo = True
            self.sincronizar()
            return self.ppu.ler_vram(addr)
        if top <= 0xB:
            self.sujo = True
            return self.cart.read_ram(addr)
        if top <= 0xD:
            return self.wram[addr & 0x1FFF]
        if addr < 0xFE00:
            # Eco da WRAM. `& 0x1FFF` fica com os 13 bits de baixo, que é o que
            # sobra dentro dos 8 KB — e é literalmente o que o chip fazia ao
            # não conferir os bits de cima.
            return self.wram[addr & 0x1FFF]
        if addr < 0xFF80:
            self.sincronizar()
            if addr == 0xFF44:
                # O LY não suja enquanto der o mesmo valor (ver `_ly_parado`).
                # Duas leituras diferentes na mesma volta, sim.
                ly = self.ppu.ly
                lido = self.ly_lido
                if lido < 0:
                    self.ly_lido = ly
                elif lido != ly:
                    self.sujo = True
                return ly
            self.sujo = True
        if addr < 0xFF00 and self.ppu.ligado and self.ppu.modo_int == 2:
            # Ler FExx enquanto a PPU varre a tabela de sprites corrompe uma
            # fileira dela. Ver `PPU.corrupcao_oam_leitura`.
            self.ppu.corrupcao_oam_leitura()
        if addr < 0xFEA0:
            return self.ppu.ler_oam(addr)
        if addr < 0xFF00:
            # A faixa proibida. Não há memória aqui, e o valor devolvido depende
            # do que a PPU está fazendo: 0x00 normalmente, 0xFF enquanto ela
            # está usando a tabela de sprites.
            return 0xFF if (self.ppu.ligado and self.ppu.modo >= 2) else 0x00
        if addr < 0xFF80:
            return self.read_io(addr)
        if addr == 0xFFFF:
            return self.ie
        return self.hram[addr - 0xFF80]

    def ler_para_dma(self, addr):
        """
        Leitura feita pelo próprio DMA, que não obedece ao bloqueio.

        Faz sentido: quem bloqueou o barramento foi o DMA, e seria absurdo ele
        bloquear a si mesmo.
        """
        top = addr >> 12
        if top <= 7:
            return self.cart.read_rom(addr)
        if top <= 9:
            return self.ppu.vram[addr & 0x1FFF]
        if top <= 0xB:
            return self.cart.read_ram(addr)
        if top <= 0xF:
            return self.wram[addr & 0x1FFF]
        return 0xFF

    # ==================================================================
    # Escrita
    # ==================================================================
    def bus_write(self, addr, val):
        """
        Grava um byte — ou aciona o hardware, conforme o endereço.

        A primeira faixa é a mais surpreendente. Escrever entre 0x0000 e 0x7FFF
        é escrever "na ROM", que por definição é só de leitura. E funciona: não
        grava nada, mas o chip dentro do cartucho escuta o barramento e usa
        esses valores como COMANDO para trocar de banco. Ver `cartridge.py`.
        """
        val &= 0xFF
        self.sujo = True

        if self.dma.ativo and addr < 0xFF00 and (
                addr >= 0xFE00 or self.dma.conflito(addr)):
            return

        top = addr >> 12
        if top <= 7:
            self.cart.write_rom(addr, val)         # comando para o MBC
        elif top <= 9:
            self.sincronizar()
            self.ppu.escrever_vram(addr, val)
        elif top <= 0xB:
            self.cart.write_ram(addr, val)
        elif top <= 0xD:
            self.wram[addr & 0x1FFF] = val
        elif addr < 0xFE00:
            self.wram[addr & 0x1FFF] = val         # eco da WRAM
        elif addr < 0xFEA0:
            self.sincronizar()
            if self.ppu.ligado and self.ppu.modo_int == 2:
                self.ppu.corrupcao_oam_escrita()
            self.ppu.escrever_oam(addr, val)
        elif addr < 0xFF00:
            # Faixa proibida: o valor some, mas a escrita ainda passa pelo
            # barramento da OAM — e corrompe, se a PPU estiver varrendo.
            self.sincronizar()
            if self.ppu.ligado and self.ppu.modo_int == 2:
                self.ppu.corrupcao_oam_escrita()
        elif addr < 0xFF80:
            # Um registrador pode ligar o timer, mudar a STAT, disparar o DMA:
            # o próximo evento pode ter chegado mais perto.
            self.sincronizar()
            self.write_io(addr, val)
            self._reprogramar()
        elif addr == 0xFFFF:
            self.ie = val
        else:
            self.hram[addr - 0xFF80] = val

    # ==================================================================
    # Registradores de hardware (FF00-FF7F)
    # ==================================================================
    #
    # Cada endereço desta faixa é um botão ligado a algum chip. Ler FF00 devolve
    # o estado dos botões; escrever FF46 dispara uma cópia de sprites; escrever
    # FF40 pode apagar a tela.
    #
    # As duas funções abaixo são só uma central telefônica: recebem o endereço e
    # passam a ligação para o módulo certo. A lógica de cada registrador mora no
    # arquivo do seu chip.

    def read_io(self, addr):
        if addr == 0xFF00:
            return self.joypad.ler()
        if addr == 0xFF01:
            return self.serial.ler_sb()
        if addr == 0xFF02:
            return self.serial.ler_sc()
        if addr == 0xFF04:
            return self.timer.ler_div()
        if addr == 0xFF05:
            return self.timer.ler_tima()
        if addr == 0xFF06:
            return self.timer.ler_tma()
        if addr == 0xFF07:
            return self.timer.ler_tac()
        if addr == 0xFF0F:
            # Só 5 interrupções existem, e os 3 bits de cima não têm fiação:
            # leem sempre 1. Devolver 0 ali reprovaria em teste.
            return self.if_ | 0xE0
        if 0xFF10 <= addr <= 0xFF3F:
            return self.apu.ler(addr)
        if addr == 0xFF46:
            return self.dma.ler()
        if 0xFF40 <= addr <= 0xFF4B:
            return self.ppu.ler_reg(addr)
        # Endereço sem ninguém do outro lado. Um barramento solto lê como 0xFF,
        # porque é para onde os resistores o puxam quando nada o controla.
        return 0xFF

    def write_io(self, addr, val):
        if addr == 0xFF00:
            self.joypad.escrever(val)
        elif addr == 0xFF01:
            self.serial.escrever_sb(val)
        elif addr == 0xFF02:
            self.serial.escrever_sc(val)
        elif addr == 0xFF04:
            # O valor escrito é ignorado: qualquer escrita aqui zera o contador.
            self.timer.escrever_div()
        elif addr == 0xFF05:
            self.timer.escrever_tima(val)
        elif addr == 0xFF06:
            self.timer.escrever_tma(val)
        elif addr == 0xFF07:
            self.timer.escrever_tac(val)
        elif addr == 0xFF0F:
            self.if_ = val & 0x1F
        elif 0xFF10 <= addr <= 0xFF3F:
            self.apu.escrever(addr, val)
        elif addr == 0xFF46:
            self.dma.escrever(val)
        elif 0xFF40 <= addr <= 0xFF4B:
            self.ppu.escrever_reg(addr, val)
        elif addr == 0xFF50:
            # Escrever aqui desliga a ROM de boot e a faz desaparecer do mapa,
            # descobrindo a ROM do cartucho por baixo. É a última coisa que a
            # ROM de boot faz, e não tem volta: só ligando o console de novo.
            self._boot_rom_ativa = False

    # ==================================================================
    # Conveniências
    # ==================================================================
    @property
    def saida_serial(self):
        """Tudo que o cartucho mandou pela porta serial desde que ligou."""
        return self.serial.saida

    @property
    def serial_bytes(self):
        """Nome antigo de `saida_serial`, mantido para os testes que o usam."""
        return self.serial.saida

    def reset(self):
        """
        Deixa o console no estado exato de quando a ROM de boot termina.

        A ROM de boot faz mais do que mostrar o logotipo: ela deixa vários
        registradores configurados, e os jogos contam com isso. Um jogo que
        assume o vídeo já ligado não o liga por conta própria, e a tela ficaria
        preta se o emulador começasse com tudo zerado.

        Os valores abaixo foram medidos num DMG real e são o que a ROM de boot
        deixa para trás.
        """
        self.cpu.reset_pos_boot(self.cart)
        self.if_ = 0xE1
        self.ie = 0x00

        # --- Timer ---
        # O contador não começa em zero: a ROM de boot leva um tempo para rodar,
        # e o contador andou junto. O byte alto vira o DIV, que vale 0xAB neste
        # ponto — e é por isso que o DIV serve de fonte de aleatoriedade para os
        # jogos: ele carrega quanto tempo o boot demorou.
        self.timer.contador = DIV_POS_BOOT
        self.timer.escrever_tac(0xF8)
        self.timer.tima = 0
        self.timer.tma = 0

        # --- Vídeo ---
        # A ROM de boot termina com a tela ligada, no fim do V-Blank: na linha
        # 153, que já lê LY = 0. Ver `PPU.estado_pos_boot`.
        self.ppu.lcdc = 0x91        # vídeo ligado, fundo ligado, sprites ligados
        self.ppu.stat = 0x00        # nenhuma fonte de interrupção ligada
        self.ppu.estado_pos_boot()
        self.ppu.bgp = 0xFC         # paleta de fundo
        # As paletas de sprite NÃO são inicializadas pela ROM de boot: elas ficam
        # com o que estava na memória. Todo jogo as configura antes de mostrar
        # sprites, e 0xFF é o valor mais comum no hardware.
        self.ppu.obp0 = 0xFF
        self.ppu.obp1 = 0xFF
        self._vram_pos_boot()

        # --- Joypad ---
        # O P1 sai com as duas linhas SELECIONADAS (bits 4 e 5 em zero), o que
        # faz o registrador ler 0xCF. A ROM de boot deixa assim ao ler os botões.
        self.joypad.selecao = 0x00

        # --- Cópia de sprites ---
        # O registrador de origem do DMA não é inicializado e lê 0xFF.
        self.dma.origem = 0xFF

        # --- Som ---
        # A ROM de boot toca o "ba-ding" da abertura, e o canal 1 chega ao jogo
        # ainda ligado. Reproduzir isso exige mais do que soltar valores nos
        # registradores: o canal precisa ser realmente disparado, senão o bit 0
        # do NR52 lê zero e um jogo que consulte o estado do som vê a coisa
        # errada.
        self.apu.escrever(0xFF26, 0xF1)   # liga o som
        self.apu.escrever(0xFF11, 0x80)   # duty 2, o do jingle
        self.apu.escrever(0xFF12, 0xF3)   # envelope: volume 15 descendo
        self.apu.escrever(0xFF14, 0x80)   # dispara o canal 1
        self.apu.escrever(0xFF24, 0x77)   # volume geral no máximo
        self.apu.escrever(0xFF25, 0xF3)   # roteamento dos canais

        # O estado acima é o do instante atual: o relógio preguiçoso parte
        # daqui. Ver `tick4`.
        self.sinc = self.cycles
        self._reprogramar()

    # O símbolo ® que a ROM de boot desenha ao lado do logotipo. Ele não vem do
    # cartucho: está gravado na própria ROM de boot, 8 linhas de 1 byte.
    MARCA_REGISTRADA = bytes((0x3C, 0x42, 0xB9, 0xA5, 0xB9, 0xA5, 0x42, 0x3C))

    def _vram_pos_boot(self):
        """
        Deixa na memória de vídeo o que a ROM de boot deixa: o logotipo.

        A animação do logotipo da Nintendo descendo não é desenhada do nada. A
        ROM de boot lê o logotipo do CABEÇALHO do cartucho (0x104-0x133), o
        amplia para o dobro do tamanho e o grava como tiles na VRAM; o ® vem da
        própria ROM de boot. Quando o jogo começa, tudo isso continua lá — a ROM
        de boot não limpa a VRAM ao sair.

        Nenhum jogo comercial depende disso, porque todos carregam os próprios
        gráficos. Mas as ROMs de teste usam: várias da Mealybug desenham o tile
        0x19 — o ® — sem nunca tê-lo carregado, contando com o que o console
        deixou ali.

        A ampliação é a do código da ROM de boot: cada bit do logotipo vira dois
        bits lado a lado, e cada linha é gravada duas vezes. Um byte do cabeçalho
        vira 4 linhas de tile — 2 para cada metade de 4 bits.
        """
        vram = self.ppu.vram
        rom = self.cart.rom
        destino = 0x0010                    # tile 1
        for i in range(0x104, 0x134):
            byte = rom[i] if i < len(rom) else 0
            for metade in (byte >> 4, byte & 0x0F):
                dobrado = 0
                for b in range(3, -1, -1):
                    bit = (metade >> b) & 1
                    dobrado = (dobrado << 2) | (bit << 1) | bit
                vram[destino] = dobrado     # só o plano de baixo: cor 1
                vram[destino + 2] = dobrado
                destino += 4
        for linha, valor in enumerate(self.MARCA_REGISTRADA):
            vram[0x0190 + linha * 2] = valor   # tile 0x19

        # O mapa: a primeira metade do logotipo na linha 8, a segunda na 9, e o
        # ® ao lado da primeira.
        for i in range(12):
            vram[0x1904 + i] = 1 + i
            vram[0x1924 + i] = 13 + i
        vram[0x1910] = 0x19

    # Um quadro inteiro: 154 linhas de 456 dots cada.
    #
    # São 144 linhas visíveis mais 10 de intervalo — o V-Blank, a pausa em que
    # a TV de tubo levava o feixe de volta ao topo da tela. Sem imagem para
    # desenhar, é a janela em que o jogo pode mexer na memória de vídeo à
    # vontade, e é para ela que quase toda rotina de atualização é programada.
    CICLOS_POR_QUADRO = 70224

    def rodar_frame(self):
        """
        Executa até a PPU terminar um quadro, e devolve a imagem pronta.

        O teto de ciclos não é excesso de cuidado. Quando o jogo DESLIGA o vídeo
        — coisa que todos fazem em transições de tela, telas de carregamento e ao
        entrar em construções — a PPU para de avançar e o fim de quadro nunca
        chega. Sem o teto, este laço giraria para sempre e a janela congelaria em
        0 quadros por segundo. Foi exatamente o que aconteceu antes de ele
        existir.

        Com o vídeo desligado, o comportamento certo é este mesmo: deixar passar
        o tempo equivalente a um quadro e devolver a tela como está.
        """
        ppu = self.ppu
        ppu.frame_pronto = False
        # A folga de uma linha inteira evita cortar por um fio um quadro
        # legítimo que tenha demorado um pouco mais que o previsto.
        limite = self.cycles + self.CICLOS_POR_QUADRO + 456
        self.limite_ciclos = limite
        # Quem mexeu no console entre um quadro e outro (o joypad, um teste)
        # pode ter mudado o que vem a seguir.
        self.sincronizar()
        self._reprogramar()

        # As referências saem para variáveis locais antes do laço. Este teste
        # roda uma vez por instrução, centenas de milhares de vezes por quadro, e
        # em Python buscar um atributo custa bem mais do que ler uma local.
        cpu = self.cpu
        passo = cpu.step
        tick4 = self.tick4

        while not ppu.frame_pronto and self.cycles < limite:
            if cpu.halted and not cpu.stopped:
                # A CPU está dormindo à espera de uma interrupção, e enquanto
                # nenhuma chega a única coisa que acontece é o tempo passar.
                # Chamar `cpu.step()` só para ele chamar `tick4()` dobraria o
                # custo de cada M-cycle à toa.
                #
                # A economia é grande porque jogos passam muito mais tempo
                # dormindo do que executando: em Pokémon, mais de 90% dos passos
                # da CPU são HALT esperando o fim do quadro. Girar aqui dá
                # exatamente o mesmo resultado pela metade do preço.
                #
                # E dá para ir além de um M-cycle por volta: até `prox`, o
                # próximo evento de algum periférico, nada pode acordar a CPU,
                # então o relógio salta direto para lá — os periféricos são
                # preguiçosos (ver `tick4`) e alcançam o presente sozinhos. No
                # evento em si, o `tick4` normal decide se a interrupção chegou.
                while (cpu.halted
                       and not (self.ie & self.if_ & 0x1F)
                       and not ppu.frame_pronto
                       and self.cycles < limite):
                    alvo = self.prox - 4
                    if alvo > limite:
                        alvo = limite
                    if alvo > self.cycles:
                        self.cycles = alvo
                    else:
                        tick4()
            passo()

        self.limite_ciclos = 1 << 62
        self.sincronizar()
        return ppu.framebuffer
