// Fills in the owner's contact email from the server's settings.
fetch("/api/contact").then((r) => r.json()).then(({ email }) => {
  const link = document.getElementById("contact");
  if (email) {
    link.href = `mailto:${email}`;
    link.textContent = email;
  }
});
