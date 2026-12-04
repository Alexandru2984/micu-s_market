document.addEventListener('DOMContentLoaded', function () {
    document.querySelectorAll('[data-password-toggle-target]').forEach(function (button) {
        button.addEventListener('click', function () {
            const input = document.getElementById(button.dataset.passwordToggleTarget);
            if (!input) return;
            const visible = input.type === 'password';
            input.type = visible ? 'text' : 'password';
            button.setAttribute('aria-pressed', String(visible));
            const icon = button.querySelector('.password-toggle-icon');
            if (icon) icon.className = visible ? 'fas fa-eye-slash password-toggle-icon' : 'fas fa-eye password-toggle-icon';
        });
    });
});
