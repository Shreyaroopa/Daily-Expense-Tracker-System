document.addEventListener('DOMContentLoaded', function() {
    const mobileToggle = document.getElementById('mobileToggle');
    const sidebar = document.getElementById('sidebar');

    if (mobileToggle && sidebar) {
        mobileToggle.addEventListener('click', function(e) {
            e.stopPropagation();
            sidebar.classList.toggle('mobile-open');
        });

        document.addEventListener('click', function(e) {
            if (sidebar.classList.contains('mobile-open') && !sidebar.contains(e.target) && e.target !== mobileToggle) {
                sidebar.classList.remove('mobile-open');
            }
        });
    }

    window.openModal = function(modalId) {
        const modal = document.getElementById(modalId);
        if (modal) {
            modal.classList.add('active');
            document.body.style.overflow = 'hidden';
        }
    };

    window.closeModal = function(modalId) {
        const modal = document.getElementById(modalId);
        if (modal) {
            modal.classList.remove('active');
            document.body.style.overflow = '';
        }
    };

    document.querySelectorAll('.modal-overlay').forEach(function(overlay) {
        overlay.addEventListener('click', function(e) {
            if (e.target === this) {
                closeModal(this.id);
            }
        });
    });

    document.querySelectorAll('.modal-close-btn, .btn-modal-cancel').forEach(function(btn) {
        btn.addEventListener('click', function() {
            const overlay = this.closest('.modal-overlay');
            if (overlay) closeModal(overlay.id);
        });
    });

    const deleteModal = document.getElementById('deleteConfirmModal');
    const deleteForm = document.getElementById('deleteConfirmForm');
    const deleteItemTitle = document.getElementById('deleteItemTitle');

    document.querySelectorAll('.btn-trigger-delete').forEach(function(btn) {
        btn.addEventListener('click', function() {
            const actionUrl = this.getAttribute('data-action');
            const itemTitle = this.getAttribute('data-title') || 'this record';

            if (deleteForm && deleteItemTitle && deleteModal) {
                deleteForm.action = actionUrl;
                deleteItemTitle.textContent = itemTitle;
                openModal('deleteConfirmModal');
            } else {
                if (confirm(`Are you sure you want to delete ${itemTitle}?`)) {
                    const form = document.createElement('form');
                    form.method = 'POST';
                    form.action = actionUrl;
                    document.body.appendChild(form);
                    form.submit();
                }
            }
        });
    });

    document.querySelectorAll('.btn-trigger-edit').forEach(function(btn) {
        btn.addEventListener('click', function() {
            const modalId = this.getAttribute('data-modal');
            const targetForm = document.querySelector(`#${modalId} form`);
            if (!targetForm) return;

            const actionUrl = this.getAttribute('data-action');
            if (actionUrl) targetForm.action = actionUrl;

            Array.from(this.attributes).forEach(function(attr) {
                if (attr.name.startsWith('data-field-')) {
                    const fieldName = attr.name.replace('data-field-', '');
                    const input = targetForm.querySelector(`[name="${fieldName}"]`);
                    if (input) {
                        input.value = attr.value;
                    }
                }
            });

            openModal(modalId);
        });
    });

    document.querySelectorAll('.btn-trigger-add-funds').forEach(function(btn) {
        btn.addEventListener('click', function() {
            const goalId = this.getAttribute('data-id');
            const goalName = this.getAttribute('data-name');
            const modal = document.getElementById('addFundsModal');
            if (modal) {
                const form = modal.querySelector('form');
                form.action = `/savings/add_funds/${goalId}`;
                const titleSpan = modal.querySelector('#fundsGoalTitle');
                if (titleSpan) titleSpan.textContent = goalName;
                openModal('addFundsModal');
            }
        });
    });

    // ── Multi-Theme Switcher (Topbar + Profile Sync) ─────────────────
    const themeWrapper = document.getElementById('themeWrapper');
    const themeToggleBtn = document.getElementById('themeToggleBtn');
    const themeDropdown = document.getElementById('themeDropdown');
    const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content') || '';

    function syncThemeUI(themeId) {
        document.documentElement.setAttribute('data-theme', themeId);
        try { localStorage.setItem('det_theme', themeId); } catch (e) {}

        document.querySelectorAll('.theme-option-btn').forEach(function(btn) {
            btn.classList.toggle('active', btn.getAttribute('data-theme-id') === themeId);
        });
        document.querySelectorAll('.theme-card-option').forEach(function(card) {
            const match = card.getAttribute('data-theme-id') === themeId;
            card.classList.toggle('active', match);
            const radio = card.querySelector('input[type="radio"]');
            if (radio) radio.checked = match;
        });

        if (typeof window.refreshChartsTheme === 'function') {
            window.refreshChartsTheme();
        }
    }

    window.setAppTheme = async function(themeId, persist = true) {
        if (!themeId) return;
        syncThemeUI(themeId);
        if (!persist) return;
        try {
            await fetch('/api/theme', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRF-Token': csrfToken
                },
                body: JSON.stringify({ theme: themeId })
            });
        } catch (e) {}
    };

    if (themeToggleBtn && themeDropdown) {
        themeToggleBtn.addEventListener('click', function(e) {
            e.stopPropagation();
            const notifDropdown = document.getElementById('notifDropdown');
            if (notifDropdown) notifDropdown.classList.remove('open');
            themeDropdown.classList.toggle('open');
        });
        document.addEventListener('click', function(e) {
            if (themeWrapper && !themeWrapper.contains(e.target)) {
                themeDropdown.classList.remove('open');
            }
        });
    }

    document.querySelectorAll('.theme-option-btn').forEach(function(btn) {
        btn.addEventListener('click', function() {
            const themeId = this.getAttribute('data-theme-id');
            window.setAppTheme(themeId, true);
            if (themeDropdown) themeDropdown.classList.remove('open');
        });
    });

    document.querySelectorAll('.theme-card-option').forEach(function(card) {
        card.addEventListener('click', function() {
            const themeId = this.getAttribute('data-theme-id');
            window.setAppTheme(themeId, true);
        });
    });

    // Close modals and dropdowns with Escape key + Quick Jump (Ctrl+K)
    const quickJumpBtn = document.getElementById('quickJumpBtn');
    const quickJumpInput = document.getElementById('quickJumpInput');
    const quickJumpList = document.getElementById('quickJumpList');

    function openQuickJump() {
        openModal('quickJumpModal');
        if (quickJumpInput) {
            quickJumpInput.value = '';
            quickJumpList?.querySelectorAll('.quick-jump-item').forEach(el => { el.style.display = 'flex'; });
            setTimeout(() => quickJumpInput.focus(), 40);
        }
    }

    if (quickJumpBtn) {
        quickJumpBtn.addEventListener('click', openQuickJump);
    }

    if (quickJumpInput && quickJumpList) {
        quickJumpInput.addEventListener('input', function() {
            const q = this.value.trim().toLowerCase();
            quickJumpList.querySelectorAll('.quick-jump-item').forEach(function(item) {
                item.style.display = item.textContent.toLowerCase().includes(q) ? 'flex' : 'none';
            });
        });
        quickJumpInput.addEventListener('keydown', function(e) {
            if (e.key === 'Enter') {
                const firstVisible = Array.from(quickJumpList.querySelectorAll('.quick-jump-item')).find(el => el.style.display !== 'none');
                if (firstVisible) firstVisible.click();
            }
        });
    }

    document.addEventListener('keydown', function(e) {
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
            e.preventDefault();
            openQuickJump();
            return;
        }
        if (e.key !== 'Escape') return;
        document.querySelectorAll('.modal-overlay.active').forEach(function(m) {
            closeModal(m.id);
        });
        if (themeDropdown) themeDropdown.classList.remove('open');
        const notifDropdown = document.getElementById('notifDropdown');
        if (notifDropdown) notifDropdown.classList.remove('open');
    });
});
