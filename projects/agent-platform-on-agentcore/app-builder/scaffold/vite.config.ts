import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";
import { viteSingleFile } from "vite-plugin-singlefile";

// The whole app becomes one dist/index.html: the platform shows it beside the
// chat and publishes it as it is. Keep this file as it is.
export default defineConfig({
  plugins: [react(), tailwindcss(), viteSingleFile()],
});
