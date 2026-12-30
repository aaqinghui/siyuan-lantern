import { createApp } from "vue";
import App from "./App.vue";
import "./style.css";
createApp(App).mount("#app");
addEventListener("pagehide", () => {
  document.documentElement.hidden = true;
});
addEventListener("pageshow", (event) => {
  if (event.persisted) location.reload();
});
