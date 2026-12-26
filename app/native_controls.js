// Streamlit 1.67 renders the calendar, popovers and tooltips outside their widgets.
function localizeControls(pt) {
    window.ledgerLensLabels?.disconnect();
    const labels = new Map([
        ["Open", "Abrir"], ["Close", "Fechar"],
        ["Clear value", "Limpar valor"], ["Clear all", "Limpar tudo"],
        ["Increment", "Aumentar"], ["Decrement", "Diminuir"],
        ["Choose date", "Escolher data"], ["Clear date", "Limpar data"],
        ["Previous month", "Mês anterior"], ["Next month", "Próximo mês"],
        ["Previous", "Anterior"], ["Next", "Próximo"],
        ["year", "ano"], ["month", "mês"], ["day", "dia"],
        ["Show/hide columns", "Mostrar ou ocultar colunas"],
        ["Download as CSV", "Baixar CSV"], ["Search", "Pesquisar"],
        ["Previous Result", "Resultado anterior"], ["Next Result", "Próximo resultado"],
        ["Close Search", "Fechar pesquisa"], ["Type to search", "Digite para pesquisar"],
        ["Select all", "Selecionar tudo"], ["(index)", "(índice)"],
        ["Fullscreen", "Tela cheia"], ["Close fullscreen", "Sair da tela cheia"],
        ["Use arrow keys to navigate dates. Enter to select. Escape to close.",
         "Use as setas para navegar pelas datas. Enter para selecionar. Esc para fechar."]
    ]);
    const months = new Map(Object.entries({
        January: "janeiro", February: "fevereiro", March: "março", April: "abril",
        May: "maio", June: "junho", July: "julho", August: "agosto",
        September: "setembro", October: "outubro", November: "novembro", December: "dezembro"
    }));
    const weekdays = new Map(Object.entries({
        Sunday: "domingo", Monday: "segunda-feira", Tuesday: "terça-feira",
        Wednesday: "quarta-feira", Thursday: "quinta-feira", Friday: "sexta-feira", Saturday: "sábado"
    }));
    const calendar = '[data-testid="stDateInputCalendar"]';
    const fields = '[data-testid="stDateInputFieldsScroller"] [role="spinbutton"]';
    const monthOptions = '[data-testid="stDateInputHeaderPickerPopover"] [role="option"][data-key]';
    const toolbar = '[data-testid="stElementToolbarButton"] button';
    const tooltip = '[role="tooltip"] > [data-testid="stTooltipContent"]';
    const menu = '[data-testid="stDataFrameColumnVisibilityMenu"]';
    const search = '[data-testid="stDataFrameResizable"] input[data-testid="search-input"]';
    const controls = [
        '[data-testid="stSelectbox"] button', '[data-testid="stMultiSelect"] button',
        '[data-testid="stDialog"] button:has(> svg[aria-hidden="true"])',
        '[data-testid="stNumberInputStepUp"]', '[data-testid="stNumberInputStepDown"]',
        '[data-testid="stDateInputCalendarButton"]', '[data-testid="stDateInputClearButton"]',
        calendar, calendar + ' [role="application"]', calendar + ' table[role="grid"]',
        calendar + ' button', calendar + ' td[role="gridcell"] [role="button"]',
        fields, toolbar, '[data-testid="stDataFrame"] .gdg-search-bar button',
        menu + ' input[type="checkbox"]'
    ].map(selector => selector + "[aria-label]").join(",");
    const leaves = [
        calendar + ' span[id]', calendar + ' h2', calendar + ' thead th',
        calendar + ' button[aria-haspopup="listbox"]',
        monthOptions,
        menu + ' label > span', '[data-testid="stDataFrameResizable"] .gdg-search-status label',
        '[data-testid="search-result-area"]', tooltip, tooltip + " p"
    ].join(",");
    const targets = pt ? [search, controls, leaves].join(",") : search;
    const originals = new WeakMap();

    function dateLabel(value, element) {
        if (!value) return;
        if (element.matches(monthOptions)) {
            const index = Number(element.dataset.key) - 1;
            if (Array.from(months.keys())[index] === value) return months.get(value);
        }
        if (element.matches(fields)) {
            const field = value.match(/^(year|month|day)(, .+)$/);
            if (field) return labels.get(field[1]) + field[2];
        }
        if (!element.matches(calendar + ", " + calendar + " *")) return;
        const heading = value.match(/^(Choose date, )?([A-Za-z]+) (\d{4})$/);
        if (heading && months.has(heading[2])) {
            return (heading[1] ? "Escolher data, " : "") + months.get(heading[2]) + " de " + heading[3];
        }
        const day = value.match(/^(Today, )?(\w+), (\w+) (\d{1,2}), (\d{4})( selected)?$/);
        if (day && weekdays.has(day[2]) && months.has(day[3])) {
            return (day[1] ? "Hoje, " : "") + weekdays.get(day[2]) + ", " + day[4] +
                " de " + months.get(day[3]) + " de " + day[5] + (day[6] ? ", selecionado" : "");
        }
        if (element.matches(calendar + " thead th")) {
            const index = element.cellIndex;
            if ("SMTWTFS"[index] === value) return "DSTQQSS"[index];
        }
        if (element.matches(calendar + ' button[aria-haspopup="listbox"]')) return months.get(value);
    }

    function set(node, name, translated) {
        if (translated == null) return;
        const value = name ? node.getAttribute(name) : node.data;
        if (translated === value) return;
        const saved = originals.get(node) || new Map();
        saved.set(name, {value, translated});
        originals.set(node, saved);
        if (name) node.setAttribute(name, translated);
        else node.data = translated;
    }

    function translate(element) {
        if (element.matches(search)) {
            set(element, "aria-label", pt ? "Pesquisar na tabela" : "Search table");
            return;
        }
        const label = element.getAttribute("aria-label");
        if (element.matches(menu + " *")) {
            const text = label ?? element.firstChild?.data;
            if (text !== "Select all" && text !== "(index)") return;
        }
        if (label && element.matches(controls)) {
            // Preserve any context supplied by the table.
            const action = element.matches(toolbar) ? label.split(": ", 1)[0] : label;
            const name = labels.get(action);
            set(element, "aria-label", name ? name + label.slice(action.length) : dateLabel(label, element));
        }
        if (element.matches(fields)) {
            const value = element.getAttribute("aria-valuetext")?.match(/^(\d{1,2} . )([A-Za-z]+)$/);
            if (value && months.has(value[2])) set(element, "aria-valuetext", value[1] + months.get(value[2]));
        }
        if (!element.matches(leaves)) return;
        const leaf = element.firstChild;
        if (leaf?.nodeType !== 3) return;
        const text = leaf.data;
        if (element.matches(tooltip + ", " + tooltip + " p")) {
            const active = document.querySelector(
                '[data-testid="stDataFrame"] [data-testid="stElementToolbarButton"] ' +
                'span.stTooltipHoverTarget:is(:hover, :focus-within)'
            );
            if (!active || !["Show/hide columns", "Download as CSV", "Search", "Fullscreen",
                "Close fullscreen"].includes(text)) return;
        }
        if (element.matches('[data-testid="search-result-area"]')) {
            const count = text.match(/^(?:(\d+) of )?(\d+) results?$/);
            if (count) set(leaf, null, (count[1] ? count[1] + " de " : "") + count[2] +
                (count[2] === "1" ? " resultado" : " resultados"));
            return;
        }
        set(leaf, null, labels.get(text) ?? dateLabel(text, element));
    }

    function scan(root) {
        if (root.matches?.(targets)) translate(root);
        root.querySelectorAll?.(targets).forEach(translate);
    }
    const observer = new MutationObserver(changes => {
        for (const change of changes) {
            const element = change.type === "characterData" ? change.target.parentElement : change.target;
            if (element?.matches?.(targets)) translate(element);
            change.addedNodes?.forEach(scan);
        }
    });
    observer.observe(document.body, {
        subtree: true, childList: true, characterData: pt,
        attributes: true, attributeFilter: ["aria-label", "aria-valuetext"]
    });
    window.ledgerLensLabels = {
        disconnect() {
            observer.disconnect();
            for (const element of document.querySelectorAll(targets)) {
                for (const node of [element, element.firstChild]) {
                    for (const [name, {value, translated}] of originals.get(node) || []) {
                        if (name && node.getAttribute(name) === translated) {
                            if (value == null) node.removeAttribute(name);
                            else node.setAttribute(name, value);
                        } else if (!name && node.data === translated) {
                            node.data = value;
                        }
                    }
                }
            }
            delete window.ledgerLensLabels;
        }
    };
    scan(document);
}
