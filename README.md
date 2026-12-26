# Ragnarok Client Monitor

A aba **Kafra Watch** lê a telemetria local do GordoKore e estima o rendimento das coletas em vendas a NPC. Veja o [guia da aba](docs/KAFRA-WATCH.md).

**Guardião dos clients** é um aplicativo local para Windows que monitora múltiplos clients e reabre seus atalhos quando fecham, congelam ou apresentam a janela **Gravity Error Handler**.

Na versão **0.3.0**, também acompanha a conexão informada pelo OpenKore e envia mudanças de estado pelo Discord. O pequeno arquivo de status substitui a comparação visual quando associado ao client, evitando que sprites ainda animados escondam uma desconexão.

A interface é inspirada no Ragnarok, com tons de pergaminho, detalhes dourados e um emblema desenhado localmente. O projeto não é afiliado à Gravity e não inclui arquivos do jogo.

![Prévia da interface com configuração demonstrativa](docs/interface.png)

## O que faz

- Permite adicionar, editar, remover e ativar ou desativar atalhos, sem uma quantidade fixa de clients.
- Identifica cada processo pelo executável e pela lista completa de argumentos do atalho.
- Reabre processos fechados e reconhece a janela de erro do Ragnarok pertencente ao processo identificado.
- Detecta imagem congelada em uma região configurável, depois de observar movimento.
- Reinicia **um client por vez**, com intervalo configurável de **60 segundos** por padrão.
- Exibe estados individuais, configuração selecionada e diário de eventos.
- Lê um heartbeat de poucos bytes do OpenKore e identifica online/offline/desconhecido, conforme informado por ele.
- Recupera desconexões persistentes, cancelando tentativas quando a conexão volta.
- Envia avisos pelo Discord com webhook local e sem repetir o contador de tempo.
- Limita tentativas consecutivas e impede que duas instâncias do monitor atuem juntas na mesma sessão do Windows.

## Central de sessões

A aba **Central de sessões** reúne perfis locais de clients e consoles. Use **Novo perfil** para escolher o tipo, o executável, os argumentos e a pasta de trabalho. A pasta é opcional e, por padrão, usa a pasta do executável quando disponível.

- Para um CMD integrado, mantenha o executável padrão do novo perfil e os argumentos `/D /Q /K`.
- Para OpenKore, crie um perfil Console com o executável usado pela sua instalação. Se usar Perl, indique `perl.exe` e informe o script nos argumentos, com a pasta do OpenKore como pasta de trabalho.
- Para um client, selecione o executável ou um atalho `.lnk` que aponte para um executável. A central tenta incorporar a janela do processo iniciado. **Soltar janela** devolve a janela à área de trabalho e permite incorporá-la novamente.
- **Importar clients monitorados** cria perfis a partir da lista da aba Clientes. Os perfis são independentes da configuração de reinício. Se o monitor estiver ativo, ele pode abrir ou reiniciar esses mesmos clients. Evite abrir duas vezes a mesma instância.
- **Encerrar sessão** encerra o processo iniciado pela central após confirmação. Ao fechar o RO Monitor com sessões abertas, será solicitada confirmação para encerrá-las.

### Abrir client e GordoKore juntos

Em **Editar perfil**, selecione o atalho do GordoKore e carregue a lista de perfis. Escolha o perfil correspondente ao client e salve. Ao abrir a sessão, a central inicia o GordoKore com `--profile` e abre o client associado. O botão **Encerrar sessão** encerra os processos vinculados após confirmação.

O atalho identifica a pasta da instalação. A central inicia `openkore.pl` com o Perl disponível no PATH. O plugin `profiles` precisa estar habilitado no GordoKore.

Com Perl de 32 bits e o módulo Win32::API disponível, o console usa um adaptador por pipes dentro da interface. Essa opção dispensa uma janela de terminal por sessão. Nas demais instalações, a central usa o console nativo do Windows e tenta incorporá-lo quando possível. O consumo do próprio processo Perl depende dos plugins e da configuração do GordoKore.

### Reduzir a renderização em segundo plano

Os clients permanecem incorporados ao mesmo contêiner durante a troca de sessões. A central alterna a visibilidade das janelas sem minimizá-las ou alterar seu tamanho. A opção **Economia** oculta o client selecionado até ser desativada.

A janela incorporada se ajusta à área disponível, preservando a proporção. Arraste as alças ↖ e ↘ nos cantos para mudar o tamanho. **Ajustar à área** restaura o maior tamanho disponível. O tamanho escolhido fica salvo no perfil. A resolução interna depende de como o client reage ao redimensionamento da janela.

O efeito sobre GPU e CPU depende do client e do modo gráfico. Alguns jogos continuam renderizando mesmo com a janela oculta. A central não altera o FPS interno nem os arquivos do jogo. Para reduzir o consumo também na aba ativa, use as opções gráficas e o limite de FPS disponíveis no próprio client. A detecção visual do monitor pode ficar suspensa enquanto a janela estiver oculta ou minimizada.

A incorporação usa `SetParent` uma vez por janela. A seleção alterna a visibilidade com `SetWindowPos`, preservando o contêiner e a geometria. Clientes em tela cheia exclusiva ou com níveis de DPI incompatíveis podem recusar a incorporação. Consulte a [documentação do Windows](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-setparent).

Para validar a troca com duas janelas de teste no Windows, execute `$env:RO_MONITOR_UI_TESTS='1'; python -m unittest discover -s tests -p test_embedded_windows.py` e remova a variável ao terminar.

Os perfis ficam em `session-profiles.json`, na pasta do programa. Argumentos são armazenados em texto simples. Evite incluir senhas.

A incorporação depende do tipo de janela e das permissões do Windows. Clients em tela cheia exclusiva, launchers que criam outro processo, diferenças de elevação ou de DPI podem impedir a incorporação. Nesse caso, a janela pode permanecer externa. O console usa entrada e saída por pipes e funciona por linhas. Programas que exigem um terminal interativo completo, sequências ANSI ou entrada por tecla podem ter limitações. Encerrar o processo principal não garante o encerramento de subprocessos criados por ele.

## Começar

Requer **Windows**, **Python 3 com tkinter** e **Windows PowerShell 5.1** (`powershell.exe`). A versão de desenvolvimento foi testada com Python 3.11. Não há dependências Python externas em tempo de execução.

1. Baixe o código em **Code → Download ZIP**, ou clone o repositório.
2. Extraia para uma pasta em que você tenha permissão de escrita. O programa salva a configuração e o histórico nessa pasta.
3. Abra **Iniciar.cmd**. Se o jogo roda como administrador, abra **Iniciar como administrador.cmd** e confirme a solicitação do Windows.
4. Use **Adicionar arquivo** para cadastrar seus atalhos `.lnk` ou executáveis `.exe`.
5. Se usa OpenKore, instale o [plugin de status](docs/OPENKORE.md) e associe seu JSON ao client. Caso contrário, teste a captura antes de habilitar a detecção visual.
6. Ajuste **Intervalo entre reinícios** e clique em **Iniciar monitoramento**.

A primeira execução cria um `config.json` **vazio**. Não é necessário copiar nem editar o arquivo de exemplo. O aplicativo começa pausado. Fechá-lo interrompe o monitoramento; ele não instala serviço nem tarefa agendada.

## Status do OpenKore e Discord

Copie `plugins/rcm_status.pl` para a pasta `plugins` de cada OpenKore. Na versão GordoKore utilizada, o comando é **`plugin load rcm_status`**: ele procura pelo nome do plugin, e não pelo caminho completo. Para carregamento seletivo (`loadPlugins 2`), inclua `rcm_status` em `loadPlugins_list` no `control/sys.txt`.

Em **Editar selecionado → Status do OpenKore**, associe o arquivo indicado no console. Em uma instalação compartilhada, cada profile usa `logs/rcm-status-<profile>.json`; sem profiles, o caminho continua `logs/rcm-status.json`. Ele atualiza aproximadamente a cada dois segundos. Ausência, erro ou falta de atualização por mais de 15 segundos resultam em **desconhecido**, sem reinício automático por esse motivo.

Em **Discord**, configure o webhook do seu canal, salve e envie o teste. Os avisos distinguem o estado do processo da conexão informada pelo OpenKore. Não é uma consulta independente ao servidor oficial. Consulte os guias para detalhes de instalação e diagnóstico.

Para iniciar pelo terminal:

```powershell
python monitor.py
```

## Reinício em sequência

Quando vários clients precisam de reinício, o monitor tenta abrir um e mantém os demais na fila. A espera mínima começa depois de abrir o atalho; durante a espera, as verificações continuam. As pendências são reavaliadas antes de qualquer ação.

O padrão de **60 segundos** é uma espera fixa, não uma confirmação de que o jogo terminou de carregar. Se o próximo client abrir antes de o anterior estar pronto, aumente para **90 segundos** ou mais. O intervalo pode variar entre 15 e 3600 segundos.

Os processos fechados aguardam inicialmente até 90 segundos antes de serem reabertos. Um processo novo também recebe 90 segundos de tolerância para carregamento antes da detecção visual. A janela Gravity Error Handler persistente pode ser recuperada antes dessa tolerância, após 10 segundos de confirmação.

## Validar a detecção de congelamento

**Imagem parada nem sempre significa jogo travado.** Pause o monitor, selecione um client e use **Testar captura**. Repita após alguns segundos para confirmar que a imagem está atualizada, inclusive com janelas parcialmente sobrepostas.

Em **Editar selecionado**, escolha uma região com movimento contínuo, mesmo com o personagem parado. Só então habilite **Detectar congelamento**. A região usa porcentagens; `25, 25, 50, 50` representa o retângulo central.

Captura preta, janela minimizada ou falha de captura suspende a detecção visual. Uma captura antiga fornecida pelo jogo pode causar um falso positivo; por isso a validação é necessária. Mesmo com detecção visual desativada, o monitor recupera processos fechados e janelas de erro reconhecidas.

## Documentação

- [Configuração e uso](docs/CONFIGURACAO.md)
- [Avisos no Discord](docs/DISCORD.md)
- [Conexão e recuperação pelo OpenKore](docs/OPENKORE.md)
- [Solução de problemas](docs/SOLUCAO-DE-PROBLEMAS.md)
- [Funcionamento e limites](docs/ARQUITETURA.md)
- [Como contribuir e executar testes](CONTRIBUTING.md)
- [Histórico de alterações](CHANGELOG.md)

## Dados locais e atualização

`config.json`, `discord.json`, arquivos `rcm-status*.json`, `monitor.log`, atalhos reais e dumps do jogo são dados locais e estão excluídos do Git. O repositório contém somente um exemplo fictício. Não publique webhooks, parâmetros de login, senhas ou conteúdo de dumps em issues.

Para atualizar uma instalação existente, feche o monitor, preserve `config.json` e substitua os arquivos do aplicativo. Os clients podem continuar abertos. Reabra o monitor e inicie as verificações novamente.

## Limites

O monitor não executa login dentro do jogo nem seleciona personagens; ele reabre o arquivo cadastrado. Os atalhos precisam apontar diretamente para um executável existente. Launchers que criam outro processo com parâmetros diferentes podem exigir adaptação.

A captura usa `PrintWindow` e pode não funcionar com alguns clients ou modos gráficos. O programa não lê memória do jogo nem injeta código. Recuperar uma janela de erro não corrige a causa interna da falha do Ragnarok.

Não há um `.exe` independente nem licença de distribuição definida nesta versão.
