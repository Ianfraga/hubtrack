"use strict";
try { document.documentElement.classList.toggle("dark-mode", localStorage.getItem("hubtrack-theme") !== "light"); } catch { document.documentElement.classList.add("dark-mode"); }
SwaggerUIBundle({ url: "/openapi.json", dom_id: "#docs", deepLinking: true, validatorUrl: null, docExpansion: "list", defaultModelsExpandDepth: 0, displayRequestDuration: true, tryItOutEnabled: false });
