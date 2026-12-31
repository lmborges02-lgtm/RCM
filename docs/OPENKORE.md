# Monitoramento pelo console GordoKore

Na **Central de sessões**, edite o perfil do client, selecione o atalho do GordoKore e carregue o perfil correspondente. Salve e abra a sessão. A central inicia ambos os processos e ativa o monitoramento automaticamente.

O adaptador `Console::ROMonitor` envia pelo pipe do console um status a cada dois segundos. O status informa a fase de inicialização, o estado de conexão do OpenKore, a sequência, a atividade de saída e a contagem de erros. As mensagens de status são removidas da área de texto. A central não captura a tela nem usa o antigo JSON de status para recuperar essas sessões.

## Recuperação

- Após a tolerância inicial de 180 segundos, uma desconexão persistente por 45 segundos inicia a recuperação. A tolerância offline pode ser alterada em **Editar perfil**.
- A inatividade de saída do console por 300 segundos também inicia a recuperação. Ajuste o tempo no perfil ou desative a recuperação por inatividade se o console costuma ficar silencioso.
- Ausência de status por 20 segundos após a inicialização, estado desconhecido persistente e cinco erros em 60 segundos também são sinais de falha.
- A central aguarda a janela independente do client antes de concluir uma recuperação. Ela reinicia primeiro o client. Se o console não indicar recuperação em até 90 segundos, reinicia o console e o client. Se o console encerrar, ambos são reiniciados diretamente.
- As ações são espaçadas globalmente por 15 segundos. A espera por sessão cresce após tentativas repetidas. Após três tentativas em 15 minutos, a sessão fica bloqueada para recuperação automática até ser rearmada em **Monitoramento**.

A aba **Monitoramento** mostra o estado e permite pausar, retomar ou rearmar cada sessão. Os eventos aparecem em **Eventos**. Mudanças de conexão também podem ser enviadas ao Discord quando configurado.

## Requisitos e limites

O GordoKore precisa estar instalado, com suporte a profiles habilitado. O Perl no PATH deve ser de 32 bits e ter `Win32::API`. A central informa a incompatibilidade antes de iniciar uma sessão vinculada. O adaptador não exige instalar o antigo plugin de status.

O estado online é o informado pelo OpenKore. Um jogo travado enquanto o console continua indicando conexão e atividade pode passar despercebido. Um console silencioso também pode provocar recuperação mesmo com o jogo funcionando. O monitor não confirma a renderização nem realiza login.

O client e o console são janelas independentes. Use **Trazer client**, **Trazer console** ou Alt+Tab. Para atalhos como Alt+Q e F1, mantenha o foco no client. O Windows pode recusar a mudança de foco solicitada pela central. Nesse caso, selecione a janela diretamente.

O console vinculado usa um relay local para encaminhar o status à central. Encerrar a sessão pela central encerra os processos vinculados. Ao fechar o monitor, escolha manter as janelas se quiser continuar usando-as sem recuperação automática. A central não reanexa sessões que permaneceram abertas após seu fechamento.

A opção **Minimizar client e console após conectar** fica em **Editar perfil** e vem ativada por padrão. A central aguarda o status online e a estabilização da janela antes de minimizar. A ação ocorre uma vez por processo, inclusive após recuperação. Se o console estiver em um terminal sem janela individual acessível, a central registra o aviso para minimização manual.

O plugin `plugins/rcm_status.pl` e o arquivo JSON continuam disponíveis para instalações antigas. A central de sessões usa o status do console.

## Diagnóstico de desempenho

O menu **Mais → Diagnóstico da sessão** mostra amostras de CPU e memória privada do client e do console. A consulta de GPU 3D é opcional e usa o maior motor 3D informado pelo Windows para cada processo. Falhas de acesso ou ausência de contadores podem deixar métricas indisponíveis.

Para estimar o custo de carga dos plugins, habilite a opção correspondente em **Editar perfil** e reabra a sessão. O adaptador mede a diferença de memória privada antes e depois de cada chamada de carregamento. O valor é aproximado e pode incluir alocações compartilhadas ou carregamentos aninhados. O diagnóstico exibe até 30 entradas com as maiores variações. A medição não altera os plugins habilitados.

A linha do tempo e as amostras podem ser exportadas manualmente em JSON. O arquivo inclui nomes locais de sessões e plugins e identificadores de processos. Revise-o antes de compartilhar.
