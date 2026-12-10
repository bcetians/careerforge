/* CareerForge AI — Vanilla JS Interactions & Accessibility Helpers */

document.addEventListener("DOMContentLoaded", function () {
  // 1. Mobile sidebar toggle
  const menuBtn = document.querySelector("[data-sidebar-toggle]");
  const sidebar = document.querySelector("[data-sidebar]");
  const overlay = document.querySelector("[data-sidebar-overlay]");

  function setSidebarOpen(open) {
    if (!sidebar) return;
    sidebar.classList.toggle("is-open", open);
    if (overlay) overlay.classList.toggle("is-open", open);
    if (menuBtn) menuBtn.setAttribute("aria-expanded", open ? "true" : "false");
  }

  if (menuBtn && sidebar) {
    menuBtn.addEventListener("click", function () {
      const isOpen = sidebar.classList.contains("is-open");
      setSidebarOpen(!isOpen);
    });
  }

  // 1b. Desktop / Laptop icon-rail sidebar collapse toggle
  const collapseBtn = document.querySelector("[data-sidebar-collapse]");
  function syncCollapseButtonState() {
    if (!collapseBtn) return;
    const isCollapsed = document.documentElement.classList.contains("sidebar-collapsed");
    collapseBtn.setAttribute("aria-pressed", isCollapsed ? "true" : "false");
    collapseBtn.setAttribute("title", isCollapsed ? "Expand sidebar labels" : "Collapse sidebar to icons");
  }
  syncCollapseButtonState();

  if (collapseBtn) {
    collapseBtn.addEventListener("click", function () {
      const collapsed = document.documentElement.classList.toggle("sidebar-collapsed");
      try {
        localStorage.setItem("cf_sidebar_collapsed", collapsed ? "true" : "false");
      } catch (e) {}
      syncCollapseButtonState();
    });
  }
  if (overlay) {
    overlay.addEventListener("click", function () {
      setSidebarOpen(false);
    });
  }
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") {
      setSidebarOpen(false);
      document.querySelectorAll(".modal-backdrop.is-open").forEach(function (modal) {
        closeModal(modal);
      });
    }
  });

  // 2. Dismissible alerts
  document.addEventListener("click", function (e) {
    const closeBtn = e.target.closest("[data-alert-close]");
    if (closeBtn) {
      const alertBox = closeBtn.closest(".alert");
      if (alertBox) alertBox.remove();
    }
  });

  // 3. Accessible Modals
  let lastFocusedElement = null;

  function openModal(modal) {
    if (!modal) return;
    lastFocusedElement = document.activeElement;
    modal.classList.add("is-open");
    modal.setAttribute("aria-hidden", "false");
    const focusable = modal.querySelector("button, [href], input, select, textarea, [tabindex]:not([tabindex='-1'])");
    if (focusable) focusable.focus();
  }

  function closeModal(modal) {
    if (!modal) return;
    modal.classList.remove("is-open");
    modal.setAttribute("aria-hidden", "true");
    if (lastFocusedElement && typeof lastFocusedElement.focus === "function") {
      lastFocusedElement.focus();
    }
  }

  document.addEventListener("click", function (e) {
    const opener = e.target.closest("[data-modal-open]");
    if (opener) {
      const targetId = opener.getAttribute("data-modal-open");
      openModal(document.getElementById(targetId));
    }
    const closer = e.target.closest("[data-modal-close]");
    if (closer) {
      closeModal(closer.closest(".modal-backdrop"));
    }
  });

  // 4. Prevent duplicate expensive AI submissions on standard forms
  document.addEventListener("submit", function (e) {
    const form = e.target;
    if (form.hasAttribute("data-prevent-double-submit")) {
      if (form.dataset.submitting === "true") {
        e.preventDefault();
        return;
      }
      form.dataset.submitting = "true";
      form.querySelectorAll('button[type="submit"]').forEach(function (btn) {
        btn.classList.add("is-loading");
        btn.setAttribute("aria-disabled", "true");
      });
    }
  });

  // Reset loading state if HTMX finishes
  document.body.addEventListener("htmx:afterRequest", function (e) {
    const elt = e.detail.elt;
    if (elt && elt.tagName === "FORM" && elt.hasAttribute("data-prevent-double-submit")) {
      elt.dataset.submitting = "false";
      elt.querySelectorAll('button[type="submit"]').forEach(function (btn) {
        btn.classList.remove("is-loading");
        btn.removeAttribute("aria-disabled");
      });
    }
  });

  // 5. Copy-to-clipboard buttons (e.g. LinkedIn optimizer)
  document.addEventListener("click", function (e) {
    const copyBtn = e.target.closest("[data-copy-target]");
    if (!copyBtn) return;
    const targetSelector = copyBtn.getAttribute("data-copy-target");
    const targetEl = document.querySelector(targetSelector);
    if (!targetEl) return;
    const text = targetEl.value !== undefined ? targetEl.value : targetEl.innerText;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(function () {
        const original = copyBtn.textContent;
        copyBtn.textContent = "Copied!";
        setTimeout(function () {
          copyBtn.textContent = original;
        }, 1600);
      });
    }
  });

  // 6. Provider-aware Model Dropdown Sync (prevents Gemini/Groq model mismatch)
  document.querySelectorAll("[data-provider-select]").forEach(function (providerSelect) {
    const form = providerSelect.closest("form");
    if (!form) return;
    const modelSelect = form.querySelector("[data-model-select]");
    if (!modelSelect) return;

    let modelsMap = {};
    try {
      modelsMap = JSON.parse(modelSelect.getAttribute("data-models-map") || "{}");
    } catch (e) {
      modelsMap = {};
    }

    function refreshModelOptions(preserveCurrent) {
      const provider = providerSelect.value;
      const list = modelsMap[provider] || [];
      const currentVal = preserveCurrent ? modelSelect.value : "";

      modelSelect.innerHTML = "";
      const autoOpt = document.createElement("option");
      autoOpt.value = "";
      autoOpt.textContent = "Auto (Recommended default)";
      modelSelect.appendChild(autoOpt);

      let matchedCurrent = false;
      list.forEach(function (pair) {
        const val = pair[0];
        const label = pair[1];
        const opt = document.createElement("option");
        opt.value = val;
        opt.textContent = label;
        if (currentVal && currentVal === val) {
          opt.selected = true;
          matchedCurrent = true;
        }
        modelSelect.appendChild(opt);
      });

      if (!matchedCurrent && list.length > 0) {
        // Default to first recommended model for the selected provider
        modelSelect.value = list[0][0];
      }
    }

    refreshModelOptions(true);
    providerSelect.addEventListener("change", function () {
      refreshModelOptions(false);
    });
  });

  // 7. Animated Progress Feedback (BCETHub Import, Resume Upload/OCR, Analyze, Enhance, Job Match)
  function startProgressSteps(panel) {
    if (!panel) return;
    panel.hidden = false;
    const steps = Array.from(panel.querySelectorAll("[data-import-step]"));
    if (steps.length > 0) {
      let idx = 0;
      steps.forEach(function (step, i) {
        step.classList.toggle("is-active", i === 0);
      });
      if (panel._cfStepTimer) window.clearInterval(panel._cfStepTimer);
      panel._cfStepTimer = window.setInterval(function () {
        idx = Math.min(idx + 1, steps.length - 1);
        steps.forEach(function (step, i) {
          step.classList.toggle("is-active", i === idx);
        });
      }, 1100);
    }
  }

  function stopProgressSteps(panel) {
    if (!panel) return;
    if (panel._cfStepTimer) {
      window.clearInterval(panel._cfStepTimer);
      panel._cfStepTimer = null;
    }
    if (!panel.classList.contains("htmx-indicator")) {
      panel.hidden = true;
    }
  }

  function bindLoadingForms(root) {
    (root || document).querySelectorAll("[data-import-loading-form]").forEach(function (form) {
      if (form.dataset.cfLoaderBound === "true") return;
      form.dataset.cfLoaderBound = "true";
      const targetSel = form.getAttribute("data-progress-target");
      function getPanel() {
        return targetSel ? document.querySelector(targetSel) : form.querySelector(".import-progress-panel");
      }

      function activateLoader(e) {
        const panel = getPanel();
        const submitter = e && e.submitter ? e.submitter : form.querySelector('button[type="submit"]');
        if (submitter) {
          submitter.classList.add("is-loading");
          const label = submitter.querySelector("[data-btn-label]");
          if (label) {
            if (!label.dataset.originalText) label.dataset.originalText = label.textContent;
            label.textContent = submitter.getAttribute("data-loading-text") || "Working...";
          }
        }
        startProgressSteps(panel);

        // Reset loader cleanly for file-download forms that stay on the same page
        const resetMs = parseInt(form.getAttribute("data-auto-reset-loading") || "0", 10);
        if (resetMs > 0) {
          window.setTimeout(function () {
            form.dataset.submitting = "false";
            form.querySelectorAll('button[type="submit"]').forEach(function (btn) {
              btn.classList.remove("is-loading");
              btn.removeAttribute("aria-disabled");
              const lbl = btn.querySelector("[data-btn-label]");
              if (lbl && lbl.dataset.originalText) lbl.textContent = lbl.dataset.originalText;
            });
            stopProgressSteps(panel);
          }, resetMs);
        }
      }

      form.addEventListener("submit", activateLoader);
      form.addEventListener("htmx:beforeRequest", activateLoader);
      form.addEventListener("htmx:afterRequest", function () {
        const panel = getPanel();
        stopProgressSteps(panel);
        form.querySelectorAll('button[type="submit"]').forEach(function (btn) {
          btn.classList.remove("is-loading");
          btn.removeAttribute("aria-disabled");
          const lbl = btn.querySelector("[data-btn-label]");
          if (lbl && lbl.dataset.originalText) lbl.textContent = lbl.dataset.originalText;
        });
      });
    });
  }

  bindLoadingForms(document);
  document.body.addEventListener("htmx:afterSwap", function (e) {
    bindLoadingForms(e.detail && e.detail.target ? e.detail.target : document);
  });
});
