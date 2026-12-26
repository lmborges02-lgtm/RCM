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

Depois de uma tolerância inicial de 180 s, uma desconexão persistente por 45 s pode reiniciar o client. A inatividade do console por 300 s, erros repetidos e falta de resposta também podem disparar a recuperação. Se o client não recuperar em 90 s, a central reinicia o console e o client. O contêiner do client é preservado.

Os tempos de desconexão e inatividade podem ser ajustados em **Editar perfil**. Sessões silenciosas podem atingir o limite de inatividade mesmo funcionando normalmente. Um jogo travado com o console ainda ativo pode passar despercebido. A central espaça reinícios e bloqueia a recuperação após três tentativas em 15 minutos, até rearmar a sessão.

Consulte o [guia de monitoramento](docs/OPENKORE.md) para detalhes e limites.

## Janela e teclado

Os clients permanecem incorporados ao trocar de sessão. **Economia** oculta a janela selecionada. Arraste as alças ↖ e ↘ para ajustar o tamanho proporcional ou use **Ajustar à área**.

Para direcionar o teclado ao client, selecione a sessão e use **Focar client**. Alguns modos gráficos ou de entrada exigem uma janela de primeiro nível. Use **Soltar janela** se o client continuar ignorando atalhos. A incorporação depende do suporte do client, das permissões e do DPI.

Ocultar a janela pode reduzir o trabalho de apresentação, mas alguns clients continuam renderizando. Para limitar a renderização interna, use as opções gráficas e de FPS disponíveis no jogo.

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
