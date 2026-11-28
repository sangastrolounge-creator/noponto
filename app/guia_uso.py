"""Guia de uso do painel do gestor (Brasil): o mesmo texto serve ao atendente do WhatsApp (cliente que já usa o
sistema) e ao botão de ajuda no canto das telas do gestor (ajuda.py). Ao lançar algo novo no painel, atualize aqui.
Só fatos de onde fica cada coisa e de como usar: nada de dados da empresa."""

GUIA = """\
Onde fica cada coisa no painel do gestor (menu lateral):
- Hoje: quem está trabalhando agora, atrasos, faltas e pedidos do dia.
- Escala: monta a semana, copia a semana anterior e avisa a equipe; trocas de turno.
- Ponto: Batidas e horas; Ajuste de ponto (corrige ou inclui marcação, fica no histórico); Problemas de ponto \
(ponto esquecido, fora do local, regras automáticas); Perguntas de fim de turno; Histórico de alterações.
- Ausências: Ausências e pedidos (atestado, folga, falta justificada); Férias; Feriados.
- Mural e Tarefas: recados e tarefas do dia para a equipe.
- Relatórios: horas, extras, atrasos e planilhas. Conformidade: AFD, AEJ e Portaria 671.
- Fechamento: fecha o período, gera a folha de ponto de cada pessoa e a planilha para o contador.
- Pagamento: valores do período (só nos planos com folha de pagamento).
- Equipe: Pessoas; Adicionar pessoa; Importar planilha; Setores; Gerentes e permissões (só o dono).
- Locais: Locais de ponto (endereço e raio do GPS); Totens (tablet com PIN).
- Configurações: Empresa e regras (jornada, tolerância, banco de horas ou hora extra, DSR, e-mail do contador); \
Configuração guiada; Regras automáticas do ponto; Assinatura e plano.
- O botão Guia (o ponto de interrogação no alto de cada tela) mostra o passo a passo na própria tela.

Como fazer:
- O funcionário bate o ponto pelo app (ou pelo navegador do celular), na tela inicial, com a localização \
conferida; se a empresa usa totem, bate no tablet com o PIN. Ponto esquecido ou errado: o funcionário pede ajuste \
pelo app, ou o gestor corrige em Ponto -> Ajuste de ponto.
- Cadastrar muita gente de uma vez: Equipe -> Importar planilha. Lá dá para baixar a planilha modelo em Excel \
(.xlsx) ou CSV, com todos os campos do cadastro (local, setor, salário, vale-transporte, documentos), preencher e \
enviar de volta; o sistema mostra uma prévia antes de salvar.
- Folha de ponto: em Fechamento, na linha de cada pessoa (ou no atalho Folha de ponto da tela Hoje). Ela sai no padrão para \
imprimir e assinar (quadro de horários, dia a dia, resumo com extras, noturno, faltas e DSR). Na própria folha há \
botões para mandar ao funcionário por e-mail e pelo WhatsApp.
- Faltas e DSR: as faltas injustificadas descontam também o DSR da semana; o cálculo aparece na hora, nos \
relatórios e na folha, não só depois de fechar. O turno de hoje que ainda não terminou não conta como atraso.
- Mandar para o contador: cadastre o e-mail do contador em Configurações -> Empresa e regras -> E-mail do \
contador. Depois, em Fechamento, cada período fechado tem "Planilha para o contador" (baixa o arquivo) e \
"Enviar ao contador" (manda a planilha por e-mail, com o resumo de faltas e DSR; a resposta do contador volta \
para o e-mail do gestor).
- Plano: Configurações -> Assinatura e plano. Plano sob medida (número de funcionários, unidades e valor \
diferentes) é feito pelo time: passe para uma pessoa.
"""
