/* Paged Monthly editor (monthly_report_paged_editor.py) and the paged Purchase
   order and Expense forms (form_pages.py). Installed once.
   1. A "#report-section-<key>" link to a section that is not the open page
      presses that page's hidden native button, so review and help links
      still reach their section.
   2. When the server opens a new page it renders a one-time marker; the
      editor scroll returns to the top so the new page starts at its title.
   Nothing observes the page between navigations: a short check starts only
   after a page control is used, so ordinary reruns pay nothing. */
if (!globalThis.ENFRAMonthlyPageJump) {
    globalThis.ENFRAMonthlyPageJump = true;
    let opened = '';
    let timer = 0;
    const settle = () => {
        const marker = document.querySelector('[data-epc-page-open]');
        const nonce = marker?.dataset?.epcPageOpen || '';
        if (!nonce || nonce === opened || marker.closest('[data-stale="true"]')) return false;
        opened = nonce;
        const scrollport = marker.closest('[data-testid="stMain"]');
        if (scrollport) scrollport.scrollTop = 0;
        globalThis.scrollTo?.(0, 0);
        return true;
    };
    const watch = () => {
        clearInterval(timer);
        let checks = 0;
        timer = setInterval(() => {
            if (settle() || ++checks > 150) clearInterval(timer);
        }, 100);
    };
    const pageControl = target => target?.closest?.(
        '[class*="st-key-monthly_page_navigation_"], [class*="st-key-form_page_navigation_"], ' +
        '[role="listbox"], [role="option"]');
    document.addEventListener('keydown', event => {
        if (event.key === 'Enter' && pageControl(event.target)) watch();
    }, true);
    document.addEventListener('click', event => {
        if (pageControl(event.target)) watch();
        if (event.defaultPrevented || event.button !== 0 ||
            event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
        const link = event.target?.closest?.('a[href^="#report-section-"]');
        if (!link) return;
        const match = /^#report-section-([a-z_]+)$/.exec(link.getAttribute('href') || '');
        if (!match || document.getElementById('report-section-' + match[1])) return;
        const button = document.querySelector('.st-key-monthly_page_jump_' + match[1] + ' button');
        if (!button || button.disabled) return;
        event.preventDefault();
        event.stopPropagation();
        watch();
        button.click();
    }, true);
}
