"""Mensagem do botão "Enviar link pelo WhatsApp" da página Equipe: o link para criar a senha, como instalar
o app no celular (Android e iPhone) e como usar o dia a dia. Ajusta o texto ao que a empresa usa: ponto pelo
celular ou só no totem, foto, ponto pelo WhatsApp e o link da Play Store (Master -> Lojas), se houver."""
from sqlalchemy.orm import Session

from .core import foto_liberada, gps_liberado
from .db import Usuario


def _android(play_url: str) -> str:
    if play_url:
        return f"• *Android*: baixe na Play Store: {play_url}"
    return ("• *Android*: abra o link no *Chrome*, toque nos três pontinhos ⋮ e em *Instalar app* "
            "(ou *Adicionar à tela inicial*).")


def mensagem(db: Session, f: Usuario, link: str, marca: str) -> str:
    from . import lojas, ponto_whatsapp
    e = f.empresa
    play = lojas.ler(db).get("play_url", "")
    partes = [f"Olá {f.primeiro_nome}! 👋",
              (f"Este é o seu acesso ao painel do {marca} da {e.nome}." if f.gestor else
               f"Este é o seu acesso ao {marca} da {e.nome}, para bater o ponto e ver a sua escala."),
              "",
              "1️⃣ *Crie a sua senha*",
              f"Toque no link e crie a sua senha: {link}",
              "O link é só seu: não repasse para ninguém.",
              "",
              "2️⃣ *Instale o app no celular*",
              _android(play),
              ("• *iPhone*: abra o link no *Safari*, toque em *Compartilhar* (o quadrado com a seta para cima) "
               "e depois em *Adicionar à Tela de Início*."),
              f"Pronto: o ícone do {marca} fica na tela do celular, como um aplicativo."]
    if f.gestor:
        partes += ["", "No painel você monta a escala, acompanha o ponto da equipe e fecha o mês."]
    else:
        partes += ["", "3️⃣ *Como usar*"]
        if gps_liberado(e):
            pede = "a localização e a câmera" if foto_liberada(e) else "a localização"
            partes += [("• *Ponto*: toque em *Bater ponto* ao chegar, ao sair e ao voltar do intervalo e ao ir "
                        f"embora. Quando o app pedir, permita {pede}."),
                       "• Sem internet? Bata mesmo assim: o ponto fica guardado e é enviado quando a conexão voltar."]
            zap = ponto_whatsapp.link(f)
            if zap:
                partes.append(f"• Também dá para bater o ponto pelo WhatsApp: {zap}")
        else:
            partes.append("• *Ponto*: na empresa, o ponto é batido no tablet (totem) com o seu PIN. "
                          "No app você acompanha tudo.")
        partes += ["• *Escala*: seus turnos e folgas da semana.",
                   "• *Horas*: as suas horas do mês.",
                   "• *Ajustes*: esqueceu de bater o ponto? Peça a correção por aqui.",
                   "• *Mural*: os recados da empresa."]
    partes += ["", "Esqueceu a senha? Peça um novo link ao seu gestor."]
    return "\n".join(partes)
