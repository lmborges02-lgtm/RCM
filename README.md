# RO Monitor

Gerenciador local de sessões de Ragnarok Online e GordoKore para Windows. O projeto não é afiliado à Gravity e não inclui arquivos do jogo.

![Prévia da interface](docs/interface.png)

## Começar

Requer Windows, Python 3 com tkinter e Windows PowerShell 5.1. O monitoramento integrado do GordoKore requer Perl de 32 bits com Win32::API no PATH.

1. Clone o repositório ou baixe o ZIP e extraia em uma pasta com permissão de escrita.
2. Abra **Iniciar.cmd**. Se os clients exigirem elevação, use **Iniciar como administrador.cmd**.
3. Na **Central de sessões**, escolha **Novo perfil**, selecione o executável ou atalho do client e informe os argumentos necessários.
4. Em **Editar perfil**, selecione o atalho do GordoKore, carregue os perfis e escolha o correspondente ao client. Salve e abra a sessão.

A central inicia o GordoKore com o perfil escolhido e abre o client associado. O monitoramento começa automaticamente. O plugin de profiles deve estar habilitado no GordoKore. Para um CMD independente, crie um perfil Console com os argumentos `/D /Q /K`.

## Monitoramento das sessões

A aba **Monitoramento** mostra os estados e as tentativas de cada sessão. O adaptador do console fornece o estado de conexão, a atividade e os erros. A recuperação usa apenas esses sinais.

Depois de uma tolerância inicial de 180 s, uma desconexão persistente por 45 s pode reiniciar o client. A inatividade do console por 300 s, erros repetidos, falta de resposta ou encerramento do client também podem disparar a recuperação. A recuperação por inatividade pode ser desativada por perfil. Se o client não recuperar em 90 s, a central reinicia o console e o client. O contêiner do client é preservado.

Os tempos de desconexão e inatividade podem ser ajustados em **Editar perfil**. Sessões silenciosas podem atingir o limite de inatividade mesmo funcionando normalmente. Um jogo travado com o console ainda ativo pode passar despercebido. A central confirma a janela antes de concluir a recuperação, aumenta a espera entre tentativas e bloqueia a recuperação após três tentativas em 15 minutos, até rearmar a sessão. A recuperação pode ser pausada no painel Monitoramento ou no menu Mais.

Consulte o [guia de monitoramento](docs/OPENKORE.md) para detalhes e limites.

## Interface e diagnóstico

A Central usa tema escuro, busca de perfis, indicadores de estado e console recolhível junto ao client. Selecione um perfil em execução para abrir a sessão. O menu **Mais → Diagnóstico da sessão** mostra CPU, RAM privada, histórico e eventos de recuperação. O botão **Exportar JSON** salva uma cópia local quando solicitado.

As métricas de processos são coletadas a cada 5 segundos. A medição opcional de GPU 3D consulta os contadores do Windows a cada 30 segundos e pode ser ativada no diagnóstico. O histórico guarda até 10 minutos e tem limite de tamanho. A opção Economia oculta a janela e registra esse estado nas amostras para comparação. O client pode continuar renderizando. Use o limite de FPS do jogo quando disponível.

Em **Editar perfil**, habilite **Medir memória ao carregar plugins na próxima abertura** para estimar a variação de memória privada durante a carga de cada plugin. Consulte os resultados no diagnóstico. A estimativa inclui alocações compartilhadas e pode incluir cargas aninhadas. Ela não representa a memória retida exclusivamente por cada plugin. A medição é opcional e não desativa plugins.

## Janela e teclado

Os clients permanecem incorporados ao trocar de sessão. Arraste as alças ↖ e ↘ para ajustar o tamanho proporcional ou use **Ajustar à área**. **Focar client** direciona o teclado ao jogo. Se o client exigir uma janela de primeiro nível, use **Soltar janela**.

Na central, **Ctrl+F** busca perfis, **Ctrl + tecla de crase** recolhe ou expande o console e **F11** alterna a tela cheia. Use o botão **Sair da tela cheia** ou Esc quando o foco estiver no gerenciador. Os atalhos do jogo dependem do modo de entrada do client.

## Outros recursos

- **Kafra Watch** acompanha a telemetria local do GordoKore e estima o rendimento das coletas. Veja o [guia](docs/KAFRA-WATCH.md).
- **Discord** envia mudanças de estado do console quando configurado. Veja o [guia](docs/DISCORD.md).
- **Eventos** registra os reinícios e os avisos da central.

## Dados locais

Os perfis ficam em `session-profiles.json`. Argumentos são armazenados em texto simples. Não inclua senhas ou tokens. Configurações, logs, webhooks e atalhos reais são excluídos do Git.

O plugin antigo de status e sua documentação permanecem disponíveis para instalações anteriores. A central de sessões não exige o plugin nem o arquivo JSON de status.

## Testes

Execute `python -m unittest discover -s tests`. Para incluir os testes opcionais de janelas no Windows, defina `RO_MONITOR_UI_TESTS=1` antes de executar. Os testes usam processos de demonstração.

Veja também [Contribuição](CONTRIBUTING.md) e o [histórico](CHANGELOG.md).
