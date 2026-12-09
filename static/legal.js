// Fills in the owner's contact email from the server's settings. Until it is
// known the page says "the site owner" as plain text: a link needs somewhere to go.
fetch("/api/contact").then((r) => r.json()).then(({ email }) => {
  if (!email) return;
  const link = document.createElement("a");
  link.href = `mailto:${email}`;
  link.textContent = email;
  document.getElementById("contact").replaceWith(link);
});
