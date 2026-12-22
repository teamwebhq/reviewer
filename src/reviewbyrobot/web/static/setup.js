// Suggested names under a field: pick one, or ask for others. The field works without this.
for (const box of document.querySelectorAll("[data-suggestions]")) {
  const names = JSON.parse(box.dataset.suggestions);
  const input = box.closest(".field").querySelector("input");
  const button = (text, act) => {
    const made = Object.assign(document.createElement("button"), { type: "button", textContent: text });
    made.addEventListener("click", act);
    return made;
  };
  let from = 0;
  const show = () => {
    const some = Array.from({ length: 6 }, (_, i) => names[(from + i) % names.length]);
    from = (from + 6) % names.length;
    more.className = "plain";
    box.replaceChildren(...some.map((name) => button(name, () => (input.value = name))), more);
  };
  const more = button("Show others", () => {
    show();
    more.focus();
  });
  show();
}
