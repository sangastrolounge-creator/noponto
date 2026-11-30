"""Dados fictícios da empresa de testes (ver app/empresa_teste.py). Nada aqui é de pessoa real."""

NOME = "Sabor da Ilha (empresa de testes)"
GESTOR_EMAIL = "gestor@empresa-teste.invalid"
LAT, LNG = -2.4985, -44.2870       # São Luís (MA), fictício
SETORES = ["Cozinha", "Salão", "Bar", "Caixa", "Administrativo"]
# nome, função, setor, salário (R$), dias de casa, início, fim, folgas (0 = segunda), perfil, gorjeta
# Escala 5x2 (EC 141): 2 folgas por semana e 8h24 de trabalho por dia (9h24 com 1 hora de intervalo).
EQUIPE = [
    ("Amanda Ribeiro Costa", "Gerente de salão", "Salão", 3800, 1400, "11:00", "20:24", {0, 1}, "pontual", False),
    ("Bruno Henrique Araújo", "Chef de cozinha", "Cozinha", 4500, 1900, "07:00", "16:24", {6, 0}, "extra", False),
    ("Camila Ferreira Lopes", "Cozinheira", "Cozinha", 2600, 800, "07:00", "16:24", {1, 2}, "pontual", False),
    ("Daniel Sousa Martins", "Auxiliar de cozinha", "Cozinha", 1800, 420, "14:00", "23:24", {2, 3}, "atrasa", False),
    ("Elaine Cristina Moraes", "Auxiliar de cozinha", "Cozinha", 1800, 300, "14:00", "23:24", {3, 4}, "falta", False),
    ("Felipe Andrade Nunes", "Sushiman", "Cozinha", 3200, 650, "15:00", "00:24", {0, 1}, "extra", False),
    ("Gabriela Mendes Rocha", "Garçonete", "Salão", 1900, 540, "11:00", "20:24", {1, 2}, "pontual", True),
    ("Henrique Barros Teixeira", "Garçom", "Salão", 1900, 260, "15:00", "00:24", {2, 3}, "atrasa", True),
    ("Isabela Castro Pinheiro", "Garçonete", "Salão", 1900, 700, "11:00", "20:24", {3, 4}, "atestado", True),
    ("João Victor Carvalho", "Garçom", "Salão", 1900, 380, "15:00", "00:24", {4, 5}, "pontual", True),
    ("Larissa Monteiro Dias", "Recepcionista", "Salão", 1850, 210, "11:00", "20:24", {6, 0}, "esquece", False),
    ("Marcos Paulo Freitas", "Bartender", "Bar", 2400, 1000, "18:00", "03:24", {0, 1}, "pontual", True),
    ("Natália Gomes Bezerra", "Bartender", "Bar", 2400, 480, "18:00", "03:24", {1, 2}, "extra", True),
    ("Otávio Ramos Pereira", "Barback", "Bar", 1700, 150, "18:00", "03:24", {2, 3}, "falta", False),
    ("Paula Regina Santos", "Operadora de caixa", "Caixa", 2000, 900, "10:00", "19:24", {3, 4}, "pontual", False),
    ("Rafael Augusto Lima", "Operador de caixa", "Caixa", 2000, 330, "14:00", "23:24", {4, 5}, "atrasa", False),
    ("Sabrina Alves Coelho", "Auxiliar administrativa", "Administrativo", 2300, 1100, "08:00", "17:24", {5, 6},
     "pontual", False),
    ("Thiago Moreira Cunha", "Estoquista", "Cozinha", 1900, 600, "07:00", "16:24", {5, 6}, "pontual", False),
    ("Vanessa Duarte Farias", "Auxiliar de limpeza", "Salão", 1750, 1250, "06:00", "15:24", {6, 0}, "pontual", False),
    ("Wesley Nogueira Prado", "Cumim", "Salão", 1700, 12, "15:00", "00:24", {5, 6}, "novo", True),
]
SEM_ASSINAR = {"Henrique Barros Teixeira", "Otávio Ramos Pereira", "Rafael Augusto Lima", "Elaine Cristina Moraes"}
GESTOR_NOME = "Gestor de Testes"
FUSO = "America/Fortaleza"
ENDERECO = "Av. Litorânea, 1000 - Calhau, São Luís - MA (endereço fictício)"
OBS = "Empresa de testes: volta ao formato original toda madrugada."
CIDADE = "São Luís"
NACIONALIDADE = "Brasileira"
CONTRATO = "Prazo indeterminado"
ATESTADO_OBS = "Atestado médico (fictício)"
FALTA_NO_MES = "Otávio Ramos Pereira"     # também falta um dia no mês atual
COLAB_ACESSO = "Gabriela Mendes Rocha"   # colaboradora que ganha senha para testar o app de ponto
