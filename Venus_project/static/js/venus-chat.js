(() => {
  const app = document.getElementById("chat-app");
  if (!app) return;

  const form = document.getElementById("chat-form");
  const input = document.getElementById("message");
  const sendButton = document.getElementById("send-message");
  const newConversationButton = document.getElementById("new-conversation");
  const stream = document.getElementById("conversation-stream");
  const welcome = document.getElementById("welcome-screen");
  const status = document.getElementById("chat-status");
  const csrfInput = form.querySelector('input[name="csrfmiddlewaretoken"]');

  const scrollDownButton = document.getElementById("scroll-down");
  const scrollBadge = scrollDownButton ? scrollDownButton.querySelector(".vm-chat-scroll-badge") : null;
  const userInitials = (app.dataset.userInitials || "").slice(0, 2) || "?";

  const initialId = Number.parseInt(app.dataset.conversationId || "", 10);
  let conversationId = Number.isInteger(initialId) && initialId > 0 ? initialId : null;
  let requestInFlight = false;
  // Stops the answer being written (button « Arrêter », Escape).
  let stopController = null;
  let lastQuestion = "";
  let unseenAnswers = 0;

  // Icônes Phosphor duotone (phosphoricons.com, licence MIT).
  const ICONS = {"copier": "<path d=\"M216,40V168H168V88H88V40Z\" opacity=\"0.2\"/><path d=\"M216,32H88a8,8,0,0,0-8,8V80H40a8,8,0,0,0-8,8V216a8,8,0,0,0,8,8H168a8,8,0,0,0,8-8V176h40a8,8,0,0,0,8-8V40A8,8,0,0,0,216,32ZM160,208H48V96H160Zm48-48H176V88a8,8,0,0,0-8-8H96V48H208Z\"/>", "coche": "<path d=\"M232,56V200a16,16,0,0,1-16,16H40a16,16,0,0,1-16-16V56A16,16,0,0,1,40,40H216A16,16,0,0,1,232,56Z\" opacity=\"0.2\"/><path d=\"M205.66,85.66l-96,96a8,8,0,0,1-11.32,0l-40-40a8,8,0,0,1,11.32-11.32L104,164.69l90.34-90.35a8,8,0,0,1,11.32,11.32Z\"/>", "utile": "<path d=\"M80,104V208H32a8,8,0,0,1-8-8V112a8,8,0,0,1,8-8Z\" opacity=\"0.2\"/><path d=\"M234,80.12A24,24,0,0,0,216,72H160V56a40,40,0,0,0-40-40,8,8,0,0,0-7.16,4.42L75.06,96H32a16,16,0,0,0-16,16v88a16,16,0,0,0,16,16H204a24,24,0,0,0,23.82-21l12-96A24,24,0,0,0,234,80.12ZM32,112H72v88H32ZM223.94,97l-12,96a8,8,0,0,1-7.94,7H88V105.89l36.71-73.43A24,24,0,0,1,144,56V80a8,8,0,0,0,8,8h64a8,8,0,0,1,7.94,9Z\"/>", "pas-utile": "<path d=\"M80,48V152H32a8,8,0,0,1-8-8V56a8,8,0,0,1,8-8Z\" opacity=\"0.2\"/><path d=\"M239.82,157l-12-96A24,24,0,0,0,204,40H32A16,16,0,0,0,16,56v88a16,16,0,0,0,16,16H75.06l37.78,75.58A8,8,0,0,0,120,240a40,40,0,0,0,40-40V184h56a24,24,0,0,0,23.82-27ZM72,144H32V56H72Zm150,21.29a7.88,7.88,0,0,1-6,2.71H152a8,8,0,0,0-8,8v24a24,24,0,0,1-19.29,23.54L88,150.11V56H204a8,8,0,0,1,7.94,7l12,96A7.87,7.87,0,0,1,222,165.29Z\"/>", "descendre": "<path d=\"M200,144l-72,72L56,144Z\" opacity=\"0.2\"/><path d=\"M207.39,140.94A8,8,0,0,0,200,136H136V40a8,8,0,0,0-16,0v96H56a8,8,0,0,0-5.66,13.66l72,72a8,8,0,0,0,11.32,0l72-72A8,8,0,0,0,207.39,140.94ZM128,204.69,75.31,152H180.69Z\"/>", "reessayer": "<path d=\"M216,128a88,88,0,1,1-88-88A88,88,0,0,1,216,128Z\" opacity=\"0.2\"/><path d=\"M240,56v48a8,8,0,0,1-8,8H184a8,8,0,0,1,0-16H211.4L184.81,71.64l-.25-.24a80,80,0,1,0-1.67,114.78,8,8,0,0,1,11,11.63A95.44,95.44,0,0,1,128,224h-1.32A96,96,0,1,1,195.75,60L224,85.8V56a8,8,0,1,1,16,0Z\"/>", "fermer": "<path d=\"M216,56V200a16,16,0,0,1-16,16H56a16,16,0,0,1-16-16V56A16,16,0,0,1,56,40H200A16,16,0,0,1,216,56Z\" opacity=\"0.2\"/><path d=\"M205.66,194.34a8,8,0,0,1-11.32,11.32L128,139.31,61.66,205.66a8,8,0,0,1-11.32-11.32L116.69,128,50.34,61.66A8,8,0,0,1,61.66,50.34L128,116.69l66.34-66.35a8,8,0,0,1,11.32,11.32L139.31,128Z\"/>", "fichier-depot": "<path d=\"M208,88H152V32Z\" opacity=\"0.2\"/><path d=\"M213.66,82.34l-56-56A8,8,0,0,0,152,24H56A16,16,0,0,0,40,40V216a16,16,0,0,0,16,16H200a16,16,0,0,0,16-16V88A8,8,0,0,0,213.66,82.34ZM160,51.31,188.69,80H160ZM200,216H56V40h88V88a8,8,0,0,0,8,8h48V216Zm-42.34-77.66a8,8,0,0,1-11.32,11.32L136,139.31V184a8,8,0,0,1-16,0V139.31l-10.34,10.35a8,8,0,0,1-11.32-11.32l24-24a8,8,0,0,1,11.32,0Z\"/>", "document": "<path d=\"M208,88H152V32Z\" opacity=\"0.2\"/><path d=\"M213.66,82.34l-56-56A8,8,0,0,0,152,24H56A16,16,0,0,0,40,40V216a16,16,0,0,0,16,16H200a16,16,0,0,0,16-16V88A8,8,0,0,0,213.66,82.34ZM160,51.31,188.69,80H160ZM200,216H56V40h88V88a8,8,0,0,0,8,8h48V216Zm-32-80a8,8,0,0,1-8,8H96a8,8,0,0,1,0-16h64A8,8,0,0,1,168,136Zm0,32a8,8,0,0,1-8,8H96a8,8,0,0,1,0-16h64A8,8,0,0,1,168,168Z\"/>"};

  function icon(name) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 256 256");
    svg.setAttribute("width", "17");
    svg.setAttribute("height", "17");
    svg.setAttribute("fill", "currentColor");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("focusable", "false");
    svg.innerHTML = ICONS[name] || "";
    return svg;
  }

  function nowLabel() {
    return new Date().toLocaleTimeString("fr-FR", {hour: "2-digit", minute: "2-digit"});
  }

  function isNearBottom() {
    return stream.scrollHeight - stream.scrollTop - stream.clientHeight < 120;
  }

  const deliveryUncertainMessage = "La confirmation n\u2019a pas \u00e9t\u00e9 re\u00e7ue. Le serveur a peut-\u00eatre trait\u00e9 votre question ; la renvoyer pourrait cr\u00e9er un doublon. Votre texte reste dans le champ. Cette interface ne permet pas de v\u00e9rifier l\u2019\u00e9tat de cette demande : contactez l\u2019administrateur avant de la renvoyer.";

  class ChatRequestError extends Error {
    constructor(message, kind = "technical", loginRequired = false) {
      super(message);
      this.name = "ChatRequestError";
      this.kind = kind;
      this.loginRequired = loginRequired;
    }
  }

  function scrollToLatest() {
    const latestMessage = stream.lastElementChild;
    if (latestMessage) {
      const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      latestMessage.scrollIntoView({block: "end", behavior: reducedMotion ? "auto" : "smooth"});
    }
    unseenAnswers = 0;
    updateScrollButton();
  }

  function updateScrollButton() {
    if (!scrollDownButton) return;
    scrollDownButton.hidden = isNearBottom();
    if (scrollBadge) {
      scrollBadge.hidden = unseenAnswers === 0;
      scrollBadge.textContent = String(unseenAnswers);
    }
    if (isNearBottom()) unseenAnswers = 0;
  }

  function clearWelcome() {
    if (welcome.isConnected) welcome.remove();
  }

  // First answer of a new conversation: give it its address and its place
  // at the top of the side list, like any conversation reopened later.
  function registerConversation(id, question) {
    const template = app.dataset.conversationUrl;
    if (!template) return;
    const url = new URL(template, window.location.href);
    url.pathname = url.pathname.replace(/\/0\/?$/, `/${id}/`);
    if (window.location.pathname !== url.pathname) {
      window.history.replaceState({}, "", url.pathname);
    }
    const label = question.replace(/\s+/g, " ").slice(0, 120);
    document.querySelectorAll("[data-vm-titre]").forEach((title) => { title.textContent = label; });
    document.title = `${label.slice(0, 60)} — Venus — ESTM`;
    const list = document.querySelector("[data-vm-recentes]");
    if (!list || list.querySelector(`a[href="${url.pathname}"]`)) return;
    const item = document.createElement("li");
    const link = document.createElement("a");
    link.className = "vm-side-conv";
    link.href = url.pathname;
    link.title = label;
    // Same markup as the server list: clock, title, time.
    const clock = document.querySelector(".vm-side-conv .vm-icon");
    if (clock) link.append(clock.cloneNode(true));
    const text = document.createElement("span");
    text.className = "vm-side-conv-titre";
    text.textContent = label;
    const time = document.createElement("time");
    time.className = "vm-side-conv-temps";
    time.dateTime = new Date().toISOString();
    time.textContent = "à l’instant";
    link.append(text, time);
    link.setAttribute("aria-current", "page");
    list.querySelectorAll("[aria-current]").forEach((other) => other.removeAttribute("aria-current"));
    item.append(link);
    list.prepend(item);
    const section = list.closest("section");
    if (section) section.hidden = false;
  }

  function makeMessage(role, text) {
    const article = document.createElement("article");
    article.className = `vm-chat-message vm-chat-message--${role}`;

    const heading = document.createElement("div");
    heading.className = "vm-chat-message-heading";

    const mark = document.createElement("span");
    mark.className = "vm-chat-message-mark";
    mark.setAttribute("aria-hidden", "true");
    mark.textContent = role === "user" ? userInitials : "V";

    const name = document.createElement("h3");
    name.textContent = role === "user" ? "Vous" : "Venus";
    const time = document.createElement("time");
    time.className = "vm-chat-message-time";
    time.textContent = nowLabel();
    heading.append(mark, name, time);

    const body = document.createElement("div");
    body.className = "vm-chat-message-body";
    const paragraph = document.createElement("p");
    paragraph.textContent = text;
    body.append(paragraph);

    article.append(heading, body);
    return {article, body};
  }

  function makePendingMessage() {
    const message = makeMessage("assistant", "");
    message.article.classList.add("vm-chat-message--pending");

    const label = document.createElement("span");
    label.className = "vm-chat-pending-label";
    label.textContent = "Venus recherche dans les documents et rédige sa réponse…";
    const indicator = document.createElement("span");
    indicator.className = "vm-chat-typing";
    indicator.setAttribute("aria-hidden", "true");
    indicator.append(document.createElement("i"), document.createElement("i"), document.createElement("i"));
    const elapsed = document.createElement("span");
    elapsed.className = "vm-chat-pending-time";
    elapsed.setAttribute("aria-hidden", "true");
    const live = document.createElement("p");
    live.className = "vm-chat-live";
    live.hidden = true;
    message.body.replaceChildren(indicator, label, elapsed, live);
    message.article.vmLabel = label;
    message.article.vmLive = live;
    const started = Date.now();
    const timer = window.setInterval(() => {
      if (!message.article.isConnected) {
        window.clearInterval(timer);
        return;
      }
      elapsed.textContent = `${Math.round((Date.now() - started) / 1000)} s`;
    }, 1000);
    return message.article;
  }

  function addNotice(message, kind = "technical", loginRequired = false) {
    const notice = document.createElement("div");
    notice.className = "vm-chat-error";
    notice.dataset.kind = kind;
    notice.setAttribute("role", "alert");
    const text = document.createElement("p");
    text.textContent = message;
    notice.append(text);

    if (loginRequired) {
      const loginUrl = new URL(app.dataset.loginUrl, window.location.href);
      if (loginUrl.origin === window.location.origin) {
        const link = document.createElement("a");
        link.href = loginUrl.href;
        link.textContent = "Se reconnecter";
        notice.append(link);
      }
    }

    if (kind === "stopped") {
      notice.removeAttribute("role");
    }

    if (kind === "service" || kind === "stopped") {
      const retry = document.createElement("button");
      retry.type = "button";
      retry.className = "vm-chat-retry";
      retry.append(icon("reessayer"), document.createTextNode("Réessayer"));
      retry.addEventListener("click", () => {
        if (requestInFlight || !input.value.trim()) return;
        notice.remove();
        form.requestSubmit();
      });
      notice.append(retry);
    }

    stream.append(notice);
    scrollToLatest();
  }

  function setBusy(busy) {
    requestInFlight = busy;
    // While Venus answers, the send button becomes « Arrêter ».
    sendButton.disabled = false;
    sendButton.classList.toggle("vm-chat-send--arreter", busy);
    sendButton.setAttribute("aria-label", busy ? "Arrêter la réponse" : "Envoyer la question");
    sendButton.title = busy ? "Arrêter la réponse (Échap)" : "Envoyer (Entrée)";
    newConversationButton.disabled = busy;
    input.disabled = busy;
    form.setAttribute("aria-busy", String(busy));
    sendButton.querySelector("span").textContent = busy ? "Arrêter" : "Envoyer";
  }

  function stopAnswer() {
    if (requestInFlight && stopController) stopController.abort();
  }

  function isAbort(error) {
    return Boolean(error) && error.name === "AbortError";
  }

  sendButton.addEventListener("click", (event) => {
    if (!requestInFlight) return;
    event.preventDefault();
    stopAnswer();
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && requestInFlight) stopAnswer();
  });

  function getHttpError(response) {
    if (response.status === 400) {
      return {
        message: "Votre question n’a pas été acceptée. Vérifiez son contenu puis réessayez.",
        kind: "validation"
      };
    }
    if (response.status === 401) {
      return {
        message: "Votre session a expiré. Connectez-vous de nouveau avant de poursuivre.",
        kind: "session",
        loginRequired: true
      };
    }
    if (response.status === 403) {
      return {
        message: "La requête a été refusée. Le jeton CSRF peut avoir expiré ou votre compte ne pas être autorisé. Rechargez la page ; si le problème persiste, contactez l’administration.",
        kind: "permission"
      };
    }
    if (response.status === 404) {
      return {
        message: "Cette conversation n’est plus accessible. Une nouvelle conversation sera créée lors de votre prochain envoi.",
        kind: "conversation"
      };
    }
    if (response.status === 503) {
      return {
        message: "Le service de réponse documentaire est temporairement indisponible (503). Votre question reste dans le champ ; vous pourrez réessayer.",
        kind: "service"
      };
    }
    if (response.status >= 500) {
      return {
        message: "Une erreur technique du serveur a interrompu la réponse. L’état de la demande est incertain ; évitez de la renvoyer avant de vérifier.",
        kind: "technical"
      };
    }
    return {
      message: `La requête a échoué (HTTP ${response.status}). Votre question reste dans le champ.`,
      kind: "http"
    };
  }

  // Live answer (15/12/2026): « attente » (questions before this one),
  // « redaction », « texte » pieces (a preview), then « fin » (the same payload
  // as the JSON answer, authoritative) or « erreur ».
  async function readLiveAnswer(response, pending) {
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let final = null;
    const handle = (event) => {
      if (event.type === "attente") {
        const n = Number(event.position) || 0;
        pending.vmLabel.textContent = n > 0
          ? `En file d’attente : ${n} question${n > 1 ? "s" : ""} avant la vôtre…`
          : "Votre question va être traitée…";
      } else if (event.type === "redaction") {
        pending.vmLabel.textContent = "Venus rédige sa réponse…";
      } else if (event.type === "texte" && typeof event.delta === "string") {
        const nearBottom = isNearBottom();
        pending.classList.add("vm-chat-message--live");
        pending.vmLive.hidden = false;
        pending.vmLive.textContent += event.delta;
        if (nearBottom) scrollToLatest();
      } else if (event.type === "fin" || event.type === "erreur") {
        final = event;
      }
    };
    for (;;) {
      const {value, done} = await reader.read();  // AbortError when stopped
      if (value) buffer += decoder.decode(value, {stream: !done});
      let cut;
      while ((cut = buffer.indexOf("\n\n")) !== -1) {
        const block = buffer.slice(0, cut);
        buffer = buffer.slice(cut + 2);
        if (block.startsWith("data: ")) {
          try {
            handle(JSON.parse(block.slice(6)));
          } catch {
            /* ignore a malformed block; the final event decides */
          }
        }
      }
      if (done) break;
    }
    if (!final) {
      throw new ChatRequestError(
        `La réponse a été interrompue. ${deliveryUncertainMessage}`,
        "protocol"
      );
    }
    if (final.type === "erreur") {
      const failure = getHttpError({status: 503});
      if (final.code === "retrieval_not_configured") {
        failure.message = "La recherche documentaire n’est pas configurée sur ce serveur : l’assistant ne peut pas encore répondre à partir des documents. Prévenez l’administrateur.";
      }
      throw new ChatRequestError(failure.message, failure.kind);
    }
    delete final.type;
    return final;
  }

  async function readErrorCode(response) {
    try {
      const data = await response.clone().json();
      return data && typeof data.code === "string" ? data.code : null;
    } catch (error) {
      return null;
    }
  }

  function validatePayload(data) {
    if (
      !data ||
      !Number.isInteger(data.conversation_id) ||
      data.conversation_id < 1 ||
      typeof data.response !== "string" ||
      data.response.trim().length === 0 ||
      !data.rag ||
      !["answered", "insufficient_context"].includes(data.rag.status) ||
      !Number.isInteger(data.rag.retrieved_count) ||
      data.rag.retrieved_count < 0 ||
      !Array.isArray(data.sources)
    ) {
      return false;
    }

    return data.sources.every((source) =>
      source &&
      Number.isInteger(source.document_id) &&
      source.document_id > 0 &&
      Number.isInteger(source.chunk_id) &&
      source.chunk_id > 0 &&
      typeof source.title === "string" &&
      source.title.trim().length > 0 &&
      typeof source.score === "number" &&
      Number.isFinite(source.score)
    );
  }

  function safeUrl(value) {
    return typeof value === "string" && value.startsWith("/") && !value.startsWith("//") ? value : "";
  }

  function documentDownloadUrl(documentId) {
    const url = new URL(app.dataset.documentDownloadUrl, window.location.href);
    if (!/\/0\/download\/?$/.test(url.pathname)) return null;
    url.pathname = url.pathname.replace(/\/0\/download\/?$/, `/${documentId}/download/`);
    return url.href;
  }

  function appendSources(
    body,
    sources,
    headingText = "Sources consultées"
  ) {
    if (!sources.length) return;

    const grouped = new Map();
    sources.forEach((source) => {
      if (!grouped.has(source.document_id)) {
        grouped.set(source.document_id, {
          title: source.title, chunkIds: [], textMatch: false, url: safeUrl(source.url), articles: [],
        });
      }
      const entry = grouped.get(source.document_id);
      if (source.text_match === true) entry.textMatch = true;
      if (!entry.chunkIds.includes(source.chunk_id)) entry.chunkIds.push(source.chunk_id);
      // Passage of the règlement: link to its article on the reading page.
      const url = safeUrl(source.url);
      if (Number.isInteger(source.article) && url &&
          !entry.articles.some((a) => a.numero === source.article)) {
        entry.articles.push({numero: source.article, titre: String(source.article_titre || ""), url});
      }
    });

    const section = document.createElement("section");
    section.className = "vm-chat-sources";
    section.setAttribute("aria-label", headingText);

    const title = document.createElement("h4");
    title.className = "vm-chat-sources-heading";
    title.textContent = headingText;
    section.append(title);

    const list = document.createElement("ul");
    list.className = "vm-chat-source-list";
    grouped.forEach((entry, documentId) => {
      const card = document.createElement("li");
      card.className = "vm-chat-source-card";

      const cardTitle = document.createElement("h5");
      cardTitle.textContent = entry.title;
      if (entry.textMatch) {
        const badge = document.createElement("span");
        badge.className = "vm-chat-source-badge";
        badge.textContent = "Correspondance textuelle avec la réponse";
        card.append(badge);
      }
      card.append(cardTitle);
      if (entry.articles.length) {
        entry.articles.sort((a, b) => a.numero - b.numero);
        const articles = document.createElement("ul");
        articles.className = "vm-chat-source-articles";
        entry.articles.forEach((article) => {
          const item = document.createElement("li");
          const link = document.createElement("a");
          link.className = "vm-chat-source-article";
          link.href = article.url;
          const numero = document.createElement("span");
          numero.textContent = `Article ${article.numero}`;
          link.append(numero, document.createTextNode(article.titre));
          item.append(link);
          articles.append(item);
        });
        card.append(articles);
      } else {
        const link = document.createElement("a");
        link.className = "vm-chat-source-link";
        link.href = entry.url || documentDownloadUrl(documentId) || "#";
        link.textContent = entry.url ? "Aperçu du document" : "Consulter le document";
        if (entry.url || documentDownloadUrl(documentId)) card.append(link);
      }
      list.append(card);
    });

    section.append(list);
    body.append(section);
  }

  async function sendOpinion(messageId, useful, buttons) {
    const csrfToken = csrfInput ? csrfInput.value : "";
    const url = new URL(app.dataset.opinionUrl, window.location.href);
    url.pathname = url.pathname.replace(/\/0\/avis\/?$/, `/${messageId}/avis/`);
    try {
      const response = await fetch(url.href, {
        method: "POST",
        credentials: "same-origin",
        headers: {"Content-Type": "application/json", "X-CSRFToken": csrfToken},
        body: JSON.stringify({utile: useful})
      });
      if (!response.ok) throw new Error(String(response.status));
      buttons.useful.setAttribute("aria-pressed", String(useful));
      buttons.notUseful.setAttribute("aria-pressed", String(!useful));
      status.textContent = useful ? "Merci, votre avis « utile » est enregistré." : "Merci, votre avis « pas utile » est enregistré.";
    } catch {
      status.textContent = "Votre avis n’a pas pu être enregistré. Réessayez plus tard.";
    }
  }

  function appendActions(article, body, data, seconds) {
    const bar = document.createElement("div");
    bar.className = "vm-chat-actions";

    const copy = document.createElement("button");
    copy.type = "button";
    copy.className = "vm-chat-action";
    copy.setAttribute("aria-label", "Copier la réponse");
    copy.title = "Copier la réponse";
    copy.append(icon("copier"));
    copy.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(data.response);
        copy.replaceChildren(icon("coche"));
        status.textContent = "Réponse copiée.";
        window.setTimeout(() => copy.replaceChildren(icon("copier")), 1800);
      } catch {
        status.textContent = "La copie n’est pas autorisée par le navigateur.";
      }
    });
    bar.append(copy);

    if (Number.isInteger(data.message_id) && app.dataset.opinionUrl) {
      const useful = document.createElement("button");
      useful.type = "button";
      useful.className = "vm-chat-action";
      useful.setAttribute("aria-pressed", "false");
      useful.setAttribute("aria-label", "Réponse utile");
      useful.title = "Réponse utile";
      useful.append(icon("utile"));
      const notUseful = document.createElement("button");
      notUseful.type = "button";
      notUseful.className = "vm-chat-action";
      notUseful.setAttribute("aria-pressed", "false");
      notUseful.setAttribute("aria-label", "Réponse pas utile");
      notUseful.title = "Réponse pas utile";
      notUseful.append(icon("pas-utile"));
      const buttons = {useful, notUseful};
      useful.addEventListener("click", () => sendOpinion(data.message_id, true, buttons));
      notUseful.addEventListener("click", () => sendOpinion(data.message_id, false, buttons));
      bar.append(useful, notUseful);
    }

    const timing = document.createElement("span");
    timing.className = "vm-chat-action-meta";
    timing.textContent = `Réponse en ${seconds} s`;
    bar.append(timing);
    body.append(bar);
  }

  function renderAnswer(data, seconds) {
    const insufficientContext = data.rag.status === "insufficient_context";
    // Demo option B: the Stub generator always abstains, so passages that were
    // really retrieved must not be presented as insufficient documents.
    const generationDisabled = app.dataset.generationDisabled === "true";
    const demoRetrieval = insufficientContext && generationDisabled && data.rag.retrieved_count > 0;
    const message = makeMessage(
      "assistant",
      demoRetrieval
        ? "Réponse non rédigée : la génération est désactivée en mode démonstration."
        : data.response
    );

    if (demoRetrieval) {
      const explanation = document.createElement("p");
      explanation.className = "vm-chat-outcome";
      explanation.textContent = "Les passages ci-dessous ont été réellement retrouvés dans les documents autorisés ; aucune réponse n’est générée dans ce mode.";
      message.body.append(explanation);
      message.article.classList.add("vm-chat-message--demo-retrieval");
    } else if (insufficientContext) {
      const explanation = document.createElement("p");
      explanation.className = "vm-chat-outcome vm-chat-outcome--abstention";
      explanation.textContent = data.rag.retrieved_count === 0
        ? "Aucun résultat documentaire accessible n’a été retrouvé pour cette question."
        : "Le contexte documentaire est insuffisant : des passages ont été retrouvés, mais ils ne permettent pas de répondre de manière fiable.";
      message.body.append(explanation);
      message.article.classList.add("vm-chat-message--abstention");
    } else {
      message.article.classList.add("vm-chat-message--answered");
      if (data.rag.mode === "structured_list") {
        const extracted = document.createElement("p");
        extracted.className = "vm-chat-outcome vm-chat-outcome--extracted";
        extracted.textContent = "Liste extraite telle quelle du document cité, sans reformulation par le modèle de langage.";
        message.body.append(extracted);
      }
      if (data.rag.truncated === true) {
        const cut = document.createElement("p");
        cut.className = "vm-chat-outcome vm-chat-outcome--truncated";
        cut.textContent = "Réponse interrompue : la limite de longueur de génération a été atteinte.";
        message.body.append(cut);
      }
      if (data.rag.coverage === "partial") {
        const partial = document.createElement("p");
        partial.className = "vm-chat-outcome vm-chat-outcome--partial";
        partial.textContent = "Réponse partielle : une partie de la question n’est pas couverte par les documents accessibles.";
        message.body.append(partial);
        message.article.classList.add("vm-chat-message--partial");
      }
    }

    const matched = data.sources.filter((source) => source.text_match === true);
    if (!insufficientContext && !demoRetrieval && matched.length > 0) {
      const ordered = matched.concat(data.sources.filter((source) => source.text_match !== true));
      appendSources(message.body, ordered, "Passages récupérés par la recherche documentaire");
      const note = document.createElement("p");
      note.className = "vm-chat-source-notice";
      note.textContent = "« Correspondance textuelle » : indicateur automatique (formulations communes avec la réponse), pas une preuve que le modèle a utilisé ce passage.";
      message.body.append(note);
    } else if (data.sources.length > 0) {
      const headingText = demoRetrieval
        ? "Passages documentaires retrouvés"
        : insufficientContext
          ? "Documents consultés — éléments insuffisants"
          : "Sources consultées";
      appendSources(message.body, data.sources, headingText);
    } else if (data.sources.length === 0 && data.rag.retrieved_count > 0) {
      const sourceNotice = document.createElement("p");
      sourceNotice.className = "vm-chat-source-notice";
      sourceNotice.textContent = "Des passages ont été récupérés, mais aucune référence exploitable n’a été renvoyée.";
      message.body.append(sourceNotice);
    } else if (!insufficientContext && data.sources.length === 0) {
      const sourceNotice = document.createElement("p");
      sourceNotice.className = "vm-chat-source-notice";
      sourceNotice.textContent = "Aucune référence documentaire n’a été renvoyée avec cette réponse.";
      message.body.append(sourceNotice);
    }

    appendActions(message.article, message.body, data, seconds);
    stream.append(message.article);
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (requestInFlight) return;

    const content = input.value.trim();
    if (!content) {
      input.focus();
      return;
    }

    const csrfToken = csrfInput ? csrfInput.value : "";
    if (!csrfToken) {
      status.textContent = "Jeton de sécurité absent. Rechargez la page puis réessayez.";
      return;
    }

    status.textContent = "";
    clearWelcome();
    lastQuestion = content;
    const started = Date.now();
    const userMessage = makeMessage("user", content).article;
    const pendingMessage = makePendingMessage();
    stream.querySelectorAll('.vm-chat-error[data-kind="stopped"]').forEach((notice) => notice.remove());
    stream.append(userMessage, pendingMessage);
    stopController = new AbortController();
    setBusy(true);
    scrollToLatest();

    const payload = {message: content};
    if (conversationId !== null) payload.conversation_id = conversationId;

    try {
      let response;
      try {
        response = await fetch(app.dataset.messageFluxUrl || app.dataset.messageUrl, {
          method: "POST",
          credentials: "same-origin",
          signal: stopController.signal,
          headers: {
            "Content-Type": "application/json",
            "X-CSRFToken": csrfToken
          },
          body: JSON.stringify(payload)
        });
      } catch (error) {
        if (isAbort(error)) throw error;
        throw new ChatRequestError(
          `La connexion réseau a échoué. ${deliveryUncertainMessage}`,
          "network"
        );
      }

      if (response.redirected) {
        conversationId = null;
        throw new ChatRequestError(
          "Le serveur a redirigé vers la connexion. Votre session a probablement expiré.",
          "session",
          true
        );
      }

      if (response.status === 404) {
        conversationId = null;
      }

      if (!response.ok) {
        const failure = getHttpError(response);
        if (response.status === 503 && (await readErrorCode(response)) === "retrieval_not_configured") {
          failure.message = "La recherche documentaire n’est pas configurée sur ce serveur : l’assistant ne peut pas encore répondre à partir des documents. Prévenez l’administrateur.";
        }
        throw new ChatRequestError(
          failure.message,
          failure.kind,
          failure.loginRequired || false
        );
      }

      const contentType = (
        response.headers.get("content-type") || ""
      ).toLowerCase();

      let data;
      if (contentType.includes("text/event-stream") && response.body) {
        data = await readLiveAnswer(response, pendingMessage);
      } else if (contentType.includes("application/json")) {
        try {
          data = await response.json();
        } catch (error) {
          if (isAbort(error)) throw error;
          throw new ChatRequestError(
            `La réponse du serveur est illisible. ${deliveryUncertainMessage}`,
            "protocol"
          );
        }
      } else {
        throw new ChatRequestError(
          `Le serveur a renvoyé un format inattendu. ${deliveryUncertainMessage}`,
          "protocol"
        );
      }

      if (!validatePayload(data)) {
        throw new ChatRequestError(
          `La réponse du serveur ne respecte pas le contrat attendu. ${deliveryUncertainMessage}`,
          "protocol"
        );
      }

      const isNew = conversationId === null;
      conversationId = data.conversation_id;
      if (isNew) registerConversation(conversationId, content);
      const readingAbove = !isNearBottom();
      pendingMessage.remove();
      renderAnswer(data, Math.max(1, Math.round((Date.now() - started) / 1000)));
      if (input.value.trim() === content) {
        input.value = "";
        autoGrow();
      }
      status.textContent = "Réponse reçue.";
      if (readingAbove) {
        unseenAnswers += 1;
        updateScrollButton();
      } else {
        scrollToLatest();
      }
    } catch (error) {
      pendingMessage.remove();
      userMessage.remove();
      let safeMessage;
      let errorKind = "technical";
      let loginRequired = false;
      if (isAbort(error)) {
        // Nothing is recorded before the end of an answer: the question simply
        // stays in the field.
        addNotice("Réponse arrêtée. Votre question est restée dans le champ.", "stopped");
        status.textContent = "Réponse arrêtée.";
        return;
      }
      if (error instanceof ChatRequestError) {
        safeMessage = error.message;
        errorKind = error.kind;
        loginRequired = error.loginRequired;
      } else {
        safeMessage = deliveryUncertainMessage;
      }
      addNotice(safeMessage, errorKind, loginRequired);
      status.textContent = "La question n’a pas été affichée comme un échange enregistré.";
    } finally {
      stopController = null;
      setBusy(false);
      input.focus();
    }
  });

  function autoGrow() {
    input.style.height = "auto";
    const lineHeight = parseFloat(getComputedStyle(input).lineHeight) || 22;
    const maxHeight = lineHeight * 6 + 24;
    input.style.height = `${Math.min(input.scrollHeight, maxHeight)}px`;
    input.style.overflowY = input.scrollHeight > maxHeight ? "auto" : "hidden";
  }

  input.addEventListener("input", autoGrow);

  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      form.requestSubmit();
      return;
    }
    // Up arrow in an empty field: take back the last question to correct it.
    if (event.key === "ArrowUp" && !input.value && lastQuestion && !requestInFlight) {
      event.preventDefault();
      input.value = lastQuestion;
      autoGrow();
      input.setSelectionRange(input.value.length, input.value.length);
    }
  });

  stream.addEventListener("scroll", updateScrollButton, {passive: true});
  if (scrollDownButton) {
    scrollDownButton.addEventListener("click", () => {
      stream.scrollTo({top: stream.scrollHeight, behavior: "smooth"});
      unseenAnswers = 0;
      window.setTimeout(updateScrollButton, 400);
    });
  }

  document.querySelectorAll("[data-suggestion]").forEach((button) => {
    button.addEventListener("click", () => {
      if (requestInFlight) return;
      input.value = button.dataset.suggestion;
      autoGrow();
      // The cards ask at once (« Poser la question »); the small topics only
      // fill the field, so that the question can be adjusted first.
      if ("envoyer" in button.dataset) {
        form.requestSubmit();
        return;
      }
      input.focus();
      input.setSelectionRange(input.value.length, input.value.length);
    });
  });

  // A reopened conversation starts at its latest message.
  if (stream.querySelector(".vm-chat-message")) {
    stream.scrollTop = stream.scrollHeight;
  }
})();
