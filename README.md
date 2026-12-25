<p align="center"><img src="docs/imagens/capa.png" alt="Painel Sam: Windows 10 para jogos" width="820"></p>

# Painel Sam

Painel para otimizar o Windows 10 para jogos. Ele deixa o Windows igual a um **perfil** de configurações, com uma chave liga/desliga para cada opção. Desligar uma opção volta ao valor que este PC tinha antes de o painel mexer em qualquer coisa.

É um único `.exe`: o perfil SamPowerPlan e o plano de energia Sam - Power vão dentro dele. Não precisa instalar nada.

**[Baixar a versão mais recente](../../releases/latest)** · feito para o Windows 10 · grátis e de código aberto

> Algumas opções **diminuem a segurança** do Windows. Leia os [avisos](#️-opções-que-diminuem-a-segurança) antes de ligar tudo.

## Como é

A tela inicial mostra quantas opções já estão iguais ao perfil, com um botão para ligar tudo e outro para voltar.

<p align="center"><img src="docs/imagens/inicio.png" alt="Tela inicial" width="820"></p>

Cada opção tem a sua chave e explica o que muda ao ligar e ao desligar.

<p align="center"><img src="docs/imagens/jogos.png" alt="Seção Jogos e desempenho" width="820"></p>

<details>
<summary><b>Ver mais telas</b></summary>

**Privacidade**

<p align="center"><img src="docs/imagens/privacidade.png" alt="Seção Privacidade" width="820"></p>

**Segurança**: cada risco vem escrito na própria opção

<p align="center"><img src="docs/imagens/seguranca.png" alt="Seção Segurança" width="820"></p>

**Energia**

<p align="center"><img src="docs/imagens/energia.png" alt="Seção Energia" width="820"></p>

**Perfis**

<p align="center"><img src="docs/imagens/perfis.png" alt="Tela de perfis" width="820"></p>

</details>

## Como funciona

1. **Leitura original:** na primeira vez que abre num PC, o painel anota como cada configuração está. Nada é mudado. Esse "antes" fica guardado em `Documentos\PainelSam\leitura-original.json`.
2. **Perfil:** o perfil em uso é a referência. Cada opção tem uma chave:
   - **ligada:** a configuração fica igual à do perfil;
   - **desligada:** volta ao valor da leitura original.
3. **Transformar este Windows** liga todas as opções de uma vez. **Voltar ao original** desliga todas.
4. Antes de aplicar, o painel pode criar um **ponto de restauração** do Windows.
5. Tudo o que o painel muda fica anotado, com o valor antigo e o novo, em `Documentos\PainelSam\Logs\painel-sam.log`.

## O que ele ajusta

| Seção | Exemplos |
|---|---|
| **Aparência** | Modo escuro, transparência, efeitos visuais, ícones da área de trabalho |
| **Barra e Iniciar** | Botões da barra de tarefas, busca sem Bing, Iniciar sem sugestões, notificações |
| **Explorador** | Extensões de arquivo visíveis, abrir em "Este Computador", sem arquivos recentes |
| **Mouse e teclado** | Sem aceleração do mouse, repetição de teclas, teclas de aderência, energia do USB |
| **Privacidade** | Telemetria no mínimo, sem anúncios e sugestões, permissões dos apps |
| **Jogos e desempenho** | Modo de Jogo, Game DVR desligado, prioridade de CPU e multimídia, interrupções |
| **Sistema** | Memória, NTFS, tempos de desligamento, Windows Update, formatos do Brasil |
| **Segurança** | UAC, proteções do processador, acesso remoto (veja os avisos abaixo) |
| **Energia** | Plano de energia Sam - Power, hibernação |
| **Serviços e tarefas** | Serviços de telemetria e extras desativados ou em manual, tarefas agendadas |
| **Rede** | DNS da Cloudflare (1.1.1.1), ajustes de TCP, economia de energia da placa de rede |
| **Boot e recursos** | Opções do `bcdedit`, recursos opcionais do Windows |
| **Debloat** | Remover apps que vêm com o Windows. **Nada é removido sem você marcar.** Os ícones são lidos dos apps instalados no seu PC. |

Cada opção mostra o que faz ao ligar e, em **Ver valores**, os valores exatos de antes e depois.

### Perfis

- O painel vem com o perfil **SamPowerPlan**.
- **Capturar deste PC** grava as configurações do seu Windows num perfil novo, sem mudar nada.
- **Salvar perfil** escolhe quais opções entram e grava um arquivo em `Documentos\PainelSam\Perfis`.
- **Importar perfil…** abre um perfil de outra pessoa. Perfis guardam o nome do PC de quem capturou: se for passar o seu para alguém, saiba que ele vai junto.

### ⚠️ Opções que diminuem a segurança

Estas opções estão no perfil SamPowerPlan. O painel avisa antes de ligar, mas leia com atenção:

- **UAC sem aviso:** programas viram administrador sem perguntar. Isso vale também para vírus.
- **Proteções Spectre/Meltdown desligadas:** o processador fica sem essas proteções.
- **SmartScreen desligado:** arquivos baixados não são verificados e abrem sem aviso.
- **Windows Update ignora as travas de compatibilidade da Microsoft.**

Se não quiser alguma delas, é só deixar a chave desligada.

### Feito para o Windows 10

O painel e o perfil foram feitos no Windows 10 (22H2). No Windows 11 ele abre e avisa: quase tudo funciona, mas algumas opções não existem lá.

## Como usar

1. Baixe o `PainelSam.exe` na página de [Releases](../../releases).
2. Abra o arquivo. O painel pede permissão de **administrador**, porque muda o registro, os serviços, os planos de energia e as opções de boot do Windows.
3. Espere a leitura original terminar.
4. Ligue as opções que quiser, uma por uma ou por seção, ou use **Transformar este Windows**. Algumas mudanças só valem depois de reiniciar o PC.

### "O Windows protegeu o seu computador"

O `.exe` não tem assinatura digital paga, por isso o Windows SmartScreen pode mostrar esse aviso. Clique em **Mais informações → Executar assim mesmo**.

Se preferir não confiar no `.exe` baixado, compile você mesmo a partir do código. As instruções estão abaixo.

### Alertas de antivírus (VirusTotal)

Alguns antivírus podem marcar o `.exe` como suspeito. Isso é **falso positivo**: o painel faz coisas que, vistas de fora, parecem com as de um programa malicioso:
- pede administrador;
- foi empacotado com o PyInstaller, que muitos antivírus olham com desconfiança;
- roda PowerShell, `powercfg`, `bcdedit`, `sc` e `schtasks` por dentro;
- muda o registro, desativa serviços e tarefas agendadas e remove apps do Windows;
- pode desligar o UAC, o SmartScreen e as proteções do processador, se você ligar essas opções.

Todo o código está aqui para quem quiser conferir. Quem preferir pode compilar o próprio `.exe` (veja "Como compilar").

### Conferir se o arquivo é o original

SHA256 do `PainelSam.exe` da versão atual (**1.0.1**):
```
C8C0EC9885DA42C139F4BC2C1A094AD428DAB74A9DC28476FA3480C4AA24CCF4
```

Para conferir, rode no PowerShell, na pasta onde o arquivo foi baixado:
```powershell
Get-FileHash .\PainelSam.exe
```

O mesmo código aparece no post de cada [Release](../../releases). Compare:
- **Idêntico:** é exatamente o arquivo publicado.
- **Diferente:** é outra versão do painel ou o arquivo foi modificado.

## Como compilar

Precisa do [Python](https://www.python.org/downloads/) 3 instalado. O `compilar.bat` instala o PyInstaller sozinho na primeira vez.

1. Baixe o código (botão **Code → Download ZIP**) e extraia.
2. Dê dois cliques em `compilar.bat`.
3. O `PainelSam.exe` aparece na mesma pasta.

Um `.exe` compilado por você não terá o mesmo SHA256 do publicado, e isso é normal.

Também dá para rodar direto pelo Python, sem compilar:
```powershell
python PainelSam.py              # abre o painel (pede administrador)
python PainelSam.py --capture    # grava o perfil deste PC sem abrir a janela
python PainelSam.py --selftest   # captura e compara com este mesmo PC, não altera nada
```

## Estrutura

```
PainelSam.py               código do painel (Python, Tkinter)
perfil-SamPowerPlan.json   perfil que vem com o painel
plano-sam.pow              plano de energia Sam - Power
PainelSam.ico              ícone do painel
versao.txt                 modelo da ficha do .exe (a versão fica no PainelSam.py)
gerar-versao.py            preenche a ficha do .exe com a versão, usado pelo compilar.bat
compilar.bat               gera o PainelSam.exe
docs\imagens\              imagens deste README
```

## Onde o painel guarda as coisas

Tudo fica em `Documentos\PainelSam`, nada vai para a internet:
- `leitura-original.json`: como o PC estava antes do painel;
- `painel-estado.json`: o que o painel já aplicou;
- `Perfis\`: os perfis;
- `Logs\painel-sam.log`: o histórico de mudanças.

## Aviso

- **Use por sua conta e risco** (veja a licença). O painel muda configurações profundas do Windows. Crie o ponto de restauração quando ele oferecer.
- Este projeto não tem ligação oficial com a Microsoft, Cloudflare, AMD, NVIDIA, Intel ou qualquer outra marca citada. Windows, Xbox, OneDrive, Cortana e os outros nomes de apps são marcas dos seus donos.

## Licença

[MIT](LICENSE)
