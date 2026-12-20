document.addEventListener('DOMContentLoaded', function() {
    const alerts = document.querySelectorAll('.alert');
    alerts.forEach(function(alert) {
        setTimeout(function() {
            alert.style.transition = 'opacity 0.5s ease, transform 0.5s ease';
            alert.style.opacity = '0';
            alert.style.transform = 'translateY(-10px)';
            setTimeout(function() { alert.remove(); }, 500);
        }, 5000);
    });

    document.querySelectorAll('.alert-close').forEach(function(btn) {
        btn.addEventListener('click', function() {
            const alert = this.closest('.alert');
            if (alert) alert.remove();
        });
    });

    const amountInputs = document.querySelectorAll('input[type="number"][name="amount"], input[name="target_amount"]');
    amountInputs.forEach(function(input) {
        input.addEventListener('input', function() {
            if (parseFloat(this.value) <= 0) {
                this.setCustomValidity('Amount must be greater than zero.');
            } else {
                this.setCustomValidity('');
            }
        });
    });

    const passwordForm = document.querySelector('form.validate-passwords');
    if (passwordForm) {
        passwordForm.addEventListener('submit', function(e) {
            const pass = passwordForm.querySelector('input[name="password"], input[name="new_password"]');
            const confirm = passwordForm.querySelector('input[name="confirm_password"]');
            if (pass && confirm && pass.value !== confirm.value) {
                e.preventDefault();
                alert('Passwords do not match. Please ensure both passwords are identical.');
                confirm.focus();
            }
        });
    }

    // Password visibility toggles
    document.querySelectorAll('.pw-toggle-btn').forEach(function(btn) {
        btn.addEventListener('click', function() {
            const targetId = this.getAttribute('data-target');
            const input = document.getElementById(targetId);
            if (!input) return;
            const show = input.type === 'password';
            input.type = show ? 'text' : 'password';
            const icon = this.querySelector('i');
            if (icon) {
                icon.classList.toggle('fa-eye', !show);
                icon.classList.toggle('fa-eye-slash', show);
            }
        });
    });

    // Auth page theme switcher (when dashboard.js is not loaded)
    const authThemeBtn = document.getElementById('authThemeToggleBtn');
    const authThemeDropdown = document.getElementById('authThemeDropdown');
    const authThemeWrapper = document.getElementById('authThemeWrapper');
    const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content') || '';

    function applyAuthTheme(themeId) {
        if (!themeId) return;
        document.documentElement.setAttribute('data-theme', themeId);
        try { localStorage.setItem('det_theme', themeId); } catch (e) {}
        document.querySelectorAll('#authThemeDropdown .theme-option-btn').forEach(function(opt) {
            opt.classList.toggle('active', opt.getAttribute('data-theme-id') === themeId);
        });
    }

    if (authThemeBtn && authThemeDropdown) {
        applyAuthTheme(document.documentElement.getAttribute('data-theme') || 'aurum');
        authThemeBtn.addEventListener('click', function(e) {
            e.stopPropagation();
            authThemeDropdown.classList.toggle('open');
        });
        document.addEventListener('click', function(e) {
            if (authThemeWrapper && !authThemeWrapper.contains(e.target)) {
                authThemeDropdown.classList.remove('open');
            }
        });
        authThemeDropdown.querySelectorAll('.theme-option-btn').forEach(function(opt) {
            opt.addEventListener('click', async function() {
                const themeId = this.getAttribute('data-theme-id');
                applyAuthTheme(themeId);
                authThemeDropdown.classList.remove('open');
                try {
                    await fetch('/api/theme', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken },
                        body: JSON.stringify({ theme: themeId })
                    });
                } catch (e) {}
            });
        });
    }
});
