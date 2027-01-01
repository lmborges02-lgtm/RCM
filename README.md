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

A aba **Monitoramento** mostra os estados de cada sessão pelo status do console GordoKore. Por padrão, o monitor preserva os processos e apenas informa problemas.

A recuperação automática pode ser habilitada em **Editar perfil**. Quando habilitada, exige conexão online anterior e pelo menos 120 s de estado offline contínuo com status recente, além da tolerância inicial de 180 s. Permite uma única tentativa de reiniciar o client por sessão. O console permanece aberto. Se a recuperação falhar ou uma nova desconexão persistir, a central solicita intervenção manual. Rearmar exige confirmação.

Erros de tarefas, silêncio, status indisponível e janela temporariamente ausente não encerram processos. O monitor legado apenas alerta. O estado do jogo depende do sinal do OpenKore e pode divergir da janela. Consulte o [guia](docs/OPENKORE.md).

Na central, **Iniciar todos** e **Iniciar marcados** abrem perfis em fila, com intervalo entre aberturas. **Mais → Encerrar todos os processos** solicita confirmação antes de encerrar as sessões.

## Interface e diagnóstico

A Central usa tema escuro, busca de perfis e indicadores de estado. O client e o console abrem em janelas independentes do Windows. Selecione um perfil em execução para consultar a sessão. O menu **Mais → Diagnóstico da sessão** mostra CPU, RAM privada, histórico e eventos de recuperação. O botão **Exportar JSON** salva uma cópia local quando solicitado.

As métricas de processos são coletadas a cada 5 segundos. A medição opcional de GPU 3D consulta os contadores do Windows a cada 30 segundos e pode ser ativada no diagnóstico. O histórico guarda até 10 minutos e tem limite de tamanho. A opção Economia oculta a janela e registra esse estado nas amostras para comparação. O client pode continuar renderizando. Use o limite de FPS do jogo quando disponível.

Em **Editar perfil**, habilite **Medir memória ao carregar plugins na próxima abertura** para estimar a variação de memória privada durante a carga de cada plugin. Consulte os resultados no diagnóstico. A estimativa inclui alocações compartilhadas e pode incluir cargas aninhadas. Ela não representa a memória retida exclusivamente por cada plugin. A medição é opcional e não desativa plugins.

## Janela e teclado

Trocar de sessão na central não minimiza nem restaura as janelas. Use **Trazer client** ou **Trazer console** para trazê-las à frente. Também é possível usar Alt+Tab e os controles de tamanho do Windows. Os atalhos do jogo funcionam com o foco na janela do client.

Por padrão, após o console indicar conexão e a janela do client estabilizar, a central minimiza o client e o console uma vez. A opção **Minimizar client e console após conectar** pode ser desativada em **Editar perfil**. Após um reinício automático, as novas janelas também são minimizadas quando a sessão conectar. Restaurar uma janela manualmente não dispara outra minimização. Se o Windows não expuser uma janela de console individual, a central registra o aviso e a janela deve ser minimizada manualmente.

Na central, **Ctrl+F** busca perfis, **Ctrl + tecla de crase** traz o console e **F11** alterna a tela cheia do gerenciador. Use o botão **Sair da tela cheia** ou Esc quando o foco estiver no gerenciador. Ao fechar o monitor, é possível manter as janelas abertas. Nesse caso, a recuperação automática para e as sessões não são reconectadas ao reabrir o monitor.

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
