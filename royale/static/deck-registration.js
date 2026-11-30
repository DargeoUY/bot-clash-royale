const registrationForm = document.querySelector("[data-deck-proof]");
if (registrationForm) {
  const form = registrationForm;
  const submit = form.querySelector('button[type="submit"]');
  const tags = [form.elements.clan, form.elements.player];
  const passwords = [form.elements.password, form.elements.password_confirmation].filter(Boolean);
  const fieldset = document.getElementById("deck-proof");
  const status = document.getElementById("deck-proof-status");
  const cards = document.getElementById("deck-proof-cards");
  const start = document.getElementById("deck-start");
  const verify = document.getElementById("deck-verify");
  let verified = false;
  let inFlight = false;
  let expiration;
  const values = () => tags.map(input => input.value).join("|");
  const update = () => submit.setAttribute("aria-disabled", String(!(verified && form.checkValidity())));
  const invalidate = () => {
    verified = false;
    clearTimeout(expiration);
    update();
  };
  form.addEventListener("input", () => {
    if (passwords.length) passwords[1].setCustomValidity(passwords[0].value === passwords[1].value ? "" : "Las contraseñas deben coincidir.");
    update();
  });
  for (const tag of tags) tag.addEventListener("input", () => {
    invalidate();
    cards.hidden = verify.hidden = true;
    status.textContent = "";
  });
  form.addEventListener("submit", event => {
    if (verified) return;
    event.preventDefault();
    status.textContent = "Todavía falta verificar las cuatro cartas del mazo.";
    fieldset.focus();
  });
  async function request(action) {
    if (inFlight || tags.some(tag => !tag.reportValidity())) return;
    const expected = values();
    const data = new URLSearchParams({csrf: form.elements.csrf.value, action,
      clan: tags[0].value, player: tags[1].value});
    inFlight = true;
    invalidate();
    status.textContent = "Consultando Clash Royale…";
    try {
      const response = await fetch(form.dataset.deckProof, {method: "POST", body: data});
      const result = await response.json();
      if (values() !== expected) return;
      if (!response.ok) throw new Error(result.error);
      cards.replaceChildren(...result.cards.map(name => {
        const item = document.createElement("li");
        item.textContent = name;
        return item;
      }));
      cards.hidden = verify.hidden = false;
      verified = result.verified;
      status.textContent = verified ? "Mazo verificado. Ya podés completar el registro." :
        action === "start" ? "Equipá estas cuatro cartas y presioná Verificar mazo." :
        "Clash Royale aún no muestra las cuatro cartas. Revisá tu mazo y volvé a verificar.";
      if (verified) expiration = setTimeout(() => {
        invalidate();
        status.textContent = "La comprobación venció. Verificá el mazo de nuevo.";
      }, 85000);
    } catch (error) {
      status.textContent = error.message || "No pudimos consultar el mazo.";
    } finally {
      inFlight = false;
      update();
    }
  }
  start.addEventListener("click", () => request("start"));
  verify.addEventListener("click", () => request("check"));
}
