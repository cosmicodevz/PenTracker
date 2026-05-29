// theme-toggle.js
// Manage dynamic theme toggling and localStorage persistence for PenDrive Tracker

(function () {
    // Determine initial theme: priority is localStorage, then fallback to dark
    const savedTheme = localStorage.getItem("pentracker-theme") || "dark";
    applyTheme(savedTheme);

    document.addEventListener("DOMContentLoaded", () => {
        // Find and attach event listener to theme toggle button
        const toggleBtn = document.getElementById("theme-toggle");
        if (toggleBtn) {
            toggleBtn.addEventListener("click", () => {
                const currentTheme = document.documentElement.getAttribute("data-theme") || "dark";
                const nextTheme = currentTheme === "dark" ? "light" : "dark";
                applyTheme(nextTheme);
                localStorage.setItem("pentracker-theme", nextTheme);
            });
        }
    });

    function applyTheme(theme) {
        document.documentElement.setAttribute("data-theme", theme);
        if (theme === "dark") {
            document.documentElement.classList.add("dark");
            document.documentElement.classList.remove("light");
        } else {
            document.documentElement.classList.add("light");
            document.documentElement.classList.remove("dark");
        }
    }

    // Expose to window for global access
    window.applyTheme = applyTheme;
})();
