# Monitoramento pelo console GordoKore

Na **Central de sessões**, edite o perfil do client, selecione o atalho do GordoKore e carregue o perfil correspondente. Salve e abra a sessão. A central inicia ambos os processos e ativa o monitoramento automaticamente.

O adaptador `Console::ROMonitor` envia pelo pipe do console um status a cada dois segundos. O status informa a fase de inicialização, o estado de conexão do OpenKore, a sequência, a atividade de saída e a contagem de erros. As mensagens de status são removidas da área de texto. A central não captura a tela nem usa o antigo JSON de status para recuperar essas sessões.

## Recuperação

- Após a tolerância inicial de 180 segundos, uma desconexão persistente por 45 segundos inicia a recuperação. A tolerância offline pode ser alterada em **Editar perfil**.
- A inatividade de saída do console por 300 segundos também inicia a recuperação. Ajuste o tempo no perfil se o personagem costuma ficar parado ou o console é silencioso.
- Ausência de status por 20 segundos após a inicialização, estado desconhecido persistente e cinco erros em 60 segundos também são sinais de falha.
- A central reinicia primeiro o client no mesmo contêiner. Se o console não indicar recuperação em até 90 segundos, reinicia o console e o client. Se o console encerrar, ambos são reiniciados diretamente.
- As ações são espaçadas globalmente por 15 segundos. Após três tentativas em 15 minutos, a sessão fica bloqueada para recuperação automática até ser rearmada em **Monitoramento**.

A aba **Monitoramento** mostra o estado e permite pausar, retomar ou rearmar cada sessão. Os eventos aparecem em **Eventos**. Mudanças de conexão também podem ser enviadas ao Discord quando configurado.

## Requisitos e limites

O GordoKore precisa estar instalado, com suporte a profiles habilitado. O Perl no PATH deve ser de 32 bits e ter `Win32::API`. A central informa a incompatibilidade antes de iniciar uma sessão vinculada. O adaptador não exige instalar o antigo plugin de status.

O estado online é o informado pelo OpenKore. Um jogo travado enquanto o console continua indicando conexão e atividade pode passar despercebido. Um console silencioso também pode provocar recuperação mesmo com o jogo funcionando. O monitor não confirma a renderização nem realiza login.

Para atalhos como Alt+Q e F1, selecione a sessão e use **Focar client**. Alguns modos de entrada ou gráficos exigem uma janela de primeiro nível. Se o jogo continuar ignorando as teclas, use **Soltar janela** e clique no client. A incorporação depende das permissões, do DPI e do suporte do client a janelas filhas.

O plugin `plugins/rcm_status.pl` e o arquivo JSON continuam disponíveis para instalações antigas. A central de sessões usa o status do console.
