// Service worker: deixa o app instalável, mostra a tela "sem internet" e recebe avisos.
const CACHE = "turno-v24";
const APP = "app-ponto";   // última tela de ponto aberta, para bater sem internet
const FIXOS = ["/offline", "/static/style.css?v=3", "/static/icone.svg", "/static/icone-192.png"];

self.addEventListener("install", (ev) => {
  ev.waitUntil(caches.open(CACHE).then((c) => c.addAll(FIXOS)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (ev) => {
  ev.waitUntil(caches.keys()
    .then((nomes) => Promise.all(nomes.filter((n) => n !== CACHE && n !== APP).map((n) => caches.delete(n))))
    .then(() => self.clients.claim()));
});

self.addEventListener("fetch", (ev) => {
  const req = ev.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== location.origin) return;
  if (url.pathname.startsWith("/static/")) {
    ev.respondWith(caches.match(req).then((r) => r || fetch(req).then((resp) => {
      const copia = resp.clone();
      caches.open(CACHE).then((c) => c.put(req, copia));
      return resp;
    })));
    return;
  }
  // Páginas: sempre da rede (os dados mudam a toda hora). A tela de ponto (/app) fica guardada a cada
  // abertura: sem rede, ela abre do aparelho e a marcação vai para a fila até a conexão voltar.
  if (req.mode === "navigate") {
    if (url.pathname === "/app") {
      ev.respondWith(fetch(req).then((resp) => {
        if (resp.ok && !resp.redirected) {
          const copia = resp.clone();
          caches.open(APP).then((c) => c.put("/app", copia));
        } else if (resp.redirected) {
          caches.delete(APP);   // saiu da conta ou a sessão venceu: não guarda a tela de outra pessoa
        }
        return resp;
      }).catch(() => caches.open(APP).then((c) => c.match("/app")).then((r) => r || caches.match("/offline"))));
      return;
    }
    if (url.pathname === "/entrar" || url.pathname === "/sair") caches.delete(APP);
    ev.respondWith(fetch(req).catch(() => caches.match("/offline")));
  }
});

self.addEventListener("push", (ev) => {
  let d = {};
  try { d = ev.data.json(); } catch (e) { d = { titulo: "Aviso", texto: ev.data ? ev.data.text() : "" }; }
  ev.waitUntil(self.registration.showNotification(d.titulo || "Aviso", {
    body: d.texto || "", icon: "/static/icone-192.png?v=4", badge: "/static/icone-192.png",
    data: { url: d.url || "/painel" },
  }));
});

self.addEventListener("notificationclick", (ev) => {
  ev.notification.close();
  const destino = ev.notification.data && ev.notification.data.url || "/painel";
  ev.waitUntil(self.clients.matchAll({ type: "window" }).then((abas) => {
    for (const a of abas) { if ("focus" in a) { a.navigate(destino); return a.focus(); } }
    return self.clients.openWindow(destino);
  }));
});
