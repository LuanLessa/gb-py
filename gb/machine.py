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

    # ==================================================================
    # Distribuição do tempo
    # ==================================================================
    def tick4(self):
        """
        Avança o console inteiro em exatamente 1 M-cycle.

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
        self.cycles += 4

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
                a._acum_amostra += 4
                if a._acum_amostra >= a.T_POR_AMOSTRA:
                    a._acum_amostra -= a.T_POR_AMOSTRA
                    a.sincronizar()
                    a.amostrar()

        # --- Porta serial ---
        if self.serial.transferindo:
            self.serial.step()

    def tick(self, t):
        """
        Avança `t` T-cycles. O valor é sempre múltiplo de 4.

        O relógio de tempo real do MBC3 é atualizado aqui, e não dentro do
        `tick4`, porque ele conta segundos de verdade: não faria diferença
        alguma consultá-lo um M-cycle antes ou depois.
        """
        for _ in range(t >> 2):
            self.tick4()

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
                return 0xFF
            if self.dma.conflito(addr):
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
            return self.ppu.ler_vram(addr)
        if top <= 0xB:
            return self.cart.read_ram(addr)
        if top <= 0xD:
            return self.wram[addr & 0x1FFF]
        if addr < 0xFE00:
            # Eco da WRAM. `& 0x1FFF` fica com os 13 bits de baixo, que é o que
            # sobra dentro dos 8 KB — e é literalmente o que o chip fazia ao
            # não conferir os bits de cima.
            return self.wram[addr & 0x1FFF]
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

        if self.dma.ativo and addr < 0xFF00 and (
                addr >= 0xFE00 or self.dma.conflito(addr)):
            return

        top = addr >> 12
        if top <= 7:
            self.cart.write_rom(addr, val)         # comando para o MBC
        elif top <= 9:
            self.ppu.escrever_vram(addr, val)
        elif top <= 0xB:
            self.cart.write_ram(addr, val)
        elif top <= 0xD:
            self.wram[addr & 0x1FFF] = val
        elif addr < 0xFE00:
            self.wram[addr & 0x1FFF] = val         # eco da WRAM
        elif addr < 0xFEA0:
            if self.ppu.ligado and self.ppu.modo_int == 2:
                self.ppu.corrupcao_oam_escrita()
            self.ppu.escrever_oam(addr, val)
        elif addr < 0xFF00:
            # Faixa proibida: o valor some, mas a escrita ainda passa pelo
            # barramento da OAM — e corrompe, se a PPU estiver varrendo.
            if self.ppu.ligado and self.ppu.modo_int == 2:
                self.ppu.corrupcao_oam_escrita()
        elif addr < 0xFF80:
            self.write_io(addr, val)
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
                while (cpu.halted
                       and not (self.ie & self.if_ & 0x1F)
                       and not ppu.frame_pronto
                       and self.cycles < limite):
                    tick4()
            passo()

        return ppu.framebuffer
