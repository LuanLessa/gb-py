# Levantamento das suítes de teste

A primeira versão deste documento, de julho de 2026, terminava assim: **Blargg
36/38, Mooneye 68/89, dmg-acid2 passa, Mealybug 0/24.** A conclusão sobre a
Mealybug era que passar exigiria "uma PPU pixel a pixel, que é uma reescrita do
módulo de vídeo — não um ajuste".

A reescrita foi feita em novembro de 2026. O placar agora:

| Suíte | Julho | Agora |
|---|---|---|
| Blargg | 36/38 | **38/38** |
| Mooneye | 68/89 | **96/96** |
| dmg-acid2 | passa | **passa, pixel a pixel** |
| Mealybug Tearoom | 0/24 | **24/24** |

O denominador da Mooneye mudou, e isso é parte da história (ver item 2).

    python tests/test_blargg.py             as ROMs da Blargg
    python tests/test_mooneye.py            a suíte da Mooneye
    python tests/test_mealybug.py           comparação de imagem com hardware real
    python tests/test_fifo.py 20000         o atalho de desenho contra o motor exato

O que segue é o que destravou cada grupo. Quase toda correção desfez uma
conclusão anterior — e por isso vale registrar.

---

## 1. O DMA bloqueava o barramento errado — 9 testes da Mooneye

Os nove testes de temporização de instrução (`jp_timing`, `call_timing`,
`ret_timing` e cia.) tinham diagnóstico feito: "no instante do salto, o nosso
DMA está no byte 155 de 160, cinco M-cycles atrasado".

O diagnóstico estava certo sobre o sintoma e errado sobre a causa. O DMA não
estava atrasado: estava bloqueando o barramento que não usava. O console tem
dois barramentos — o da VRAM e o externo (ROM, RAM do cartucho, WRAM) —, e a
cópia só ocupa aquele de onde lê. Esses testes copiam da VRAM e rodam código na
WRAM durante a cópia. Além disso, no barramento ocupado a CPU não lê 0xFF: lê o
byte que o DMA está transportando. Ver `DMA.conflito`.

## 2. O executor pulava nove ROMs que valiam

`test_mooneye.py` tratava o sufixo `-GS` como "Game Boy Color ou Super Game
Boy". Na nomenclatura da Mooneye, G é o grupo DMG+Pocket e S o grupo Super Game
Boy: `-GS` quer dizer "vale para os dois" — e portanto para nós.

Da mesma família: `bootrom_dumper` não é teste (copia a ROM de boot, que um
emulador sem ROM de boot não tem) e `madness/mgb_*` mede um comportamento do
Game Boy Pocket; os dois saíram da conta. E os dois testes visuais da suíte, que
não anunciam resultado nos registradores, passaram a ser comparados com as
imagens esperadas que a própria Mooneye publica. O denominador final é 96.

## 3. A PPU nova — `gb/fifo.py`

A PPU antiga desenhava a linha inteira no fim do modo 3. A nova tem dois
caminhos, descritos no README em "A PPU em dois caminhos": um motor que imita a
fila de pixels dot a dot, portado do comportamento DMG do DocBoy, e um atalho
tile a tile para as linhas comuns, provado equivalente por um teste diferencial.

A linha do tempo também foi refeita com os instantes medidos em hardware: o LY
muda no dot 453 da linha anterior, a interrupção do modo 2 sai no 452, o STAT
mostra modo 3 no 78, a primeira linha depois de ligar a tela não busca sprites,
a linha 153 lê LY = 0 desde o dot 1.

## 4. Três constantes de fase

Três números definem como o relógio da CPU se alinha ao do vídeo, e cada um foi
calibrado contra um teste que o mede diretamente:

- `DOTS_AO_LIGAR = 2` — o dot em que a varredura começa quando a tela é ligada.
  O `lcdon_timing` traz uma tabela com 24 leituras de LY, STAT, OAM e VRAM; só o
  2 acerta todas.
- `DOT_POS_BOOT = 394` — o dot da linha 153 em que a ROM de boot entrega o
  controle. Confirmado pelo `hblank_ly_scx_timing`.
- `FASE_ESCRITA = 2` — a CPU lê no último dot do M-cycle mas escreve no
  segundo. Confirmado pelo `lcdon_write_timing`, e decisivo para a Mealybug.

## 5. A CPU atendia interrupções no instante errado

Os `intr_2_*` erravam todos por exatamente uma volta de laço, e nenhum ajuste da
PPU os consertava. A causa estava em dois detalhes do SM83:

1. A CPU confere os pedidos de interrupção **depois** de buscar o opcode. Havendo
   pedido, o opcode é descartado e o M-cycle da busca vira o primeiro do
   despacho.
2. O HALT busca o opcode seguinte antes de dormir. Acordar não custa uma busca —
   e o par `EI; HALT` com um pedido já esperando empilha o endereço do próprio
   HALT.

Isso destravou os `intr_2_*`, o `stat_lyc_onoff` e, de brinde, o `rapid_toggle`
do timer.

## 6. O ® que a ROM de boot deixa — 9 testes da Mealybug

Com a PPU nova, nove testes da Mealybug continuavam falhando, e a imagem de
diferença mostrava a nossa tela **vazia**. Não era a PPU: esses testes desenham
o tile 0x19 — o ® — sem nunca carregá-lo, contando com o que a ROM de boot deixa
na memória de vídeo. `Machine._vram_pos_boot` agora reproduz isso.

Uma observação de método: numa rodada anterior, o placar de 24/24 foi anunciado
e não se confirmou no repositório. Desta vez a Mealybug foi conferida por três
caminhos — o `test_mealybug.py`, a tela gerada pelo próprio `main.py --png`
comparada com as imagens baixadas do repositório oficial, e uma folha de
contato com as 24 telas lado a lado.

## 7. Os últimos da Mooneye

- **`boot_div`**: a versão de julho varreu os 256 valores do byte baixo do DIV e
  não achou nenhum. Com a CPU corrigida, um rastro das seis leituras mostrou o
  contador 4 T-cycles adiantado: `0xABC8`.
- **`boot_sclk_align`**: o relógio da serial é o bit 8 do mesmo contador do DIV,
  e não um cronômetro disparado pela escrita no SC.
- **`multicart_rom_8Mb`**: coletâneas usam o MBC1 com a fiação dos bancos
  deslocada um bit (MBC1M), reconhecidas pelo segundo logotipo no banco 0x10.

## 8. Os dois últimos da Blargg

- **`dmg_sound 10-wave trigger while on`**: o redisparo do canal 3 corrompe a
  memória de onda quando a busca da amostra vai acontecer na **próxima** batida
  do canal, e copia o byte que **ia** ser lido. A versão antiga disparava quando
  a busca tinha acabado de acontecer.
- **`oam_bug 8-instr_effect`**: a corrupção da OAM deixou de ser disparada por
  instrução e passou a ser disparada pelo acesso ao barramento, com as fórmulas
  de leitura do SameBoy, que variam conforme a fileira varrida.

O `oam_bug 7-timing_effect` passa, mas leva mais tempo emulado do que o limite
padrão de `test_blargg.py`, e aparece lá como "sem veredito".

---

## O que fica de fora

- **Mealybug**: sete ROMs só têm captura de Game Boy Color.
- **Mooneye**: 18 ROMs exigem outro hardware (Color, Super Game Boy, Advance,
  Pocket ou a primeira revisão do DMG).
- **SameSuite**: não é executado. Quase todos os testes exigem Color ou Super
  Game Boy; segundo o README da própria suíte, só `apu/div_write_trigger`,
  `apu/div_write_trigger_10` e `interrupt/ei_delay_halt` se aplicam a um DMG, e
  as ROMs precisam ser montadas com o RGBDS.
