document.addEventListener('DOMContentLoaded', function() {
    document.querySelectorAll('.account-menu, .mobile-menu').forEach(function (menu) {
        document.addEventListener('click', function (event) {
            if (!menu.contains(event.target)) menu.open = false;
        });
        menu.addEventListener('keydown', function (event) {
            if (event.key === 'Escape') { menu.open = false; menu.querySelector('summary').focus(); }
        });
    });
    const badge = document.getElementById('unread-count');
    if (!badge) {
        return;
    }

    const unreadCountUrl = badge.dataset.unreadCountUrl;
    if (!unreadCountUrl) {
        return;
    }

    function checkUnreadMessages() {
        fetch(unreadCountUrl)
            .then(response => response.json())
            .then(data => {
                if (data.unread_count > 0) {
                    badge.textContent = data.unread_count;
                    badge.hidden = false;
                } else {
                    badge.hidden = true;
                }
            })
            .catch(error => {
                console.log('Error checking unread messages:', error);
            });
    }

    checkUnreadMessages();
    setInterval(checkUnreadMessages, 30000);
});
