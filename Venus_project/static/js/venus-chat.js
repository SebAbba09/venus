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

  let conversationId = null;
  let requestInFlight = false;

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
  }

  function clearWelcome() {
    if (welcome.isConnected) welcome.remove();
  }

  function makeMessage(role, text) {
    const article = document.createElement("article");
    article.className = `vm-chat-message vm-chat-message--${role}`;

    const heading = document.createElement("div");
    heading.className = "vm-chat-message-heading";

    const mark = document.createElement("span");
    mark.className = "vm-chat-message-mark";
    mark.setAttribute("aria-hidden", "true");
    mark.textContent = role === "user" ? "V" : "V";

    const name = document.createElement("h3");
    name.textContent = role === "user" ? "Vous" : "Venus M2";
    heading.append(mark, name);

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
    label.className = "vm-chat-sr-only";
    label.textContent = "Venus M2 prépare une réponse.";
    const indicator = document.createElement("span");
    indicator.className = "vm-chat-typing";
    indicator.setAttribute("aria-hidden", "true");
    indicator.append(document.createElement("i"), document.createElement("i"), document.createElement("i"));
    message.body.replaceChildren(label, indicator);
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

    stream.append(notice);
    scrollToLatest();
  }

  function setBusy(busy) {
    requestInFlight = busy;
    sendButton.disabled = busy;
    newConversationButton.disabled = busy;
    input.disabled = busy;
    form.setAttribute("aria-busy", String(busy));
    sendButton.querySelector("span").textContent = busy ? "Envoi…" : "Envoyer";
  }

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
        grouped.set(source.document_id, {title: source.title, chunkIds: [], textMatch: false});
      }
      if (source.text_match === true) grouped.get(source.document_id).textMatch = true;
      const chunkIds = grouped.get(source.document_id).chunkIds;
      if (!chunkIds.includes(source.chunk_id)) chunkIds.push(source.chunk_id);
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
      const reference = document.createElement("p");
      reference.className = "vm-chat-source-reference";
      const passageCount = entry.chunkIds.length;
      reference.textContent = `Réf. document ${documentId} · ${passageCount} passage${passageCount > 1 ? "s" : ""}`;

      const passages = document.createElement("ul");
      passages.className = "vm-chat-passage-list";
      entry.chunkIds.forEach((chunkId) => {
        const passage = document.createElement("li");
        passage.textContent = `Passage ${chunkId}`;
        passages.append(passage);
      });

      card.append(cardTitle, reference, passages);
      const downloadUrl = documentDownloadUrl(documentId);
      if (downloadUrl) {
        const link = document.createElement("a");
        link.className = "vm-chat-source-link";
        link.href = downloadUrl;
        link.textContent = "Consulter le document";
        card.append(link);
      }
      list.append(card);
    });

    section.append(list);
    body.append(section);
  }

  function renderAnswer(data) {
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
    const userMessage = makeMessage("user", content).article;
    const pendingMessage = makePendingMessage();
    stream.append(userMessage, pendingMessage);
    setBusy(true);
    scrollToLatest();

    const payload = {message: content};
    if (conversationId !== null) payload.conversation_id = conversationId;

    try {
      let response;
      try {
        response = await fetch(app.dataset.messageUrl, {
          method: "POST",
          credentials: "same-origin",
          headers: {
            "Content-Type": "application/json",
            "X-CSRFToken": csrfToken
          },
          body: JSON.stringify(payload)
        });
      } catch {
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

      if (!contentType.includes("application/json")) {
        throw new ChatRequestError(
          `Le serveur a renvoyé un format inattendu. ${deliveryUncertainMessage}`,
          "protocol"
        );
      }

      let data;
      try {
        data = await response.json();
      } catch {
        throw new ChatRequestError(
          `La réponse du serveur est illisible. ${deliveryUncertainMessage}`,
          "protocol"
        );
      }

      if (!validatePayload(data)) {
        throw new ChatRequestError(
          `La réponse du serveur ne respecte pas le contrat attendu. ${deliveryUncertainMessage}`,
          "protocol"
        );
      }

      conversationId = data.conversation_id;
      pendingMessage.remove();
      renderAnswer(data);
      if (input.value.trim() === content) input.value = "";
      status.textContent = "Réponse reçue.";
      scrollToLatest();
    } catch (error) {
      pendingMessage.remove();
      userMessage.remove();
      let safeMessage;
      let errorKind = "technical";
      let loginRequired = false;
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
      setBusy(false);
      input.focus();
    }
  });

  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      form.requestSubmit();
    }
  });

  document.querySelectorAll("[data-suggestion]").forEach((button) => {
    button.addEventListener("click", () => {
      if (requestInFlight) return;
      input.value = button.dataset.suggestion;
      input.focus();
      input.setSelectionRange(input.value.length, input.value.length);
    });
  });

  newConversationButton.addEventListener("click", () => {
    if (requestInFlight) return;
    conversationId = null;
    stream.replaceChildren(welcome);
    status.textContent = "Nouvelle conversation prête.";
    input.focus();
  });
})();
