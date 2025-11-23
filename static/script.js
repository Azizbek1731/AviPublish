document.addEventListener("DOMContentLoaded", () => {
  const yearEl = document.getElementById("year");
  if (yearEl) {
    yearEl.textContent = new Date().getFullYear();
  }

  const burgerBtn = document.getElementById("burgerBtn");
  const navLinks = document.getElementById("navLinks");

  if (burgerBtn && navLinks) {
    burgerBtn.addEventListener("click", () => {
      navLinks.classList.toggle("open");
    });

    navLinks.querySelectorAll("a").forEach((link) => {
      link.addEventListener("click", () => {
        navLinks.classList.remove("open");
      });
    });
  }

  // Post o'chirishdan oldin tasdiqlash
  document.querySelectorAll(".delete-post-form").forEach((form) => {
    form.addEventListener("submit", (e) => {
      const ok = confirm("Rostdan ham bu postni o'chirmoqchimisiz?");
      if (!ok) {
        e.preventDefault();
      }
    });
  });
});
