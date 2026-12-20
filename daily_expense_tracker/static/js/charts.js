function getThemeChartTokens() {
    const styles = getComputedStyle(document.documentElement);
    const readVar = (name, fallback) => styles.getPropertyValue(name).trim() || fallback;
    return {
        text: readVar('--chart-text', '#64748b'),
        grid: readVar('--chart-grid', '#f1f5f9'),
        border: readVar('--chart-border', '#ffffff'),
        tooltipBg: readVar('--chart-tooltip-bg', '#091220'),
        linePrimary: readVar('--chart-line-primary', '#0f172a'),
        lineFill: readVar('--chart-line-fill', 'rgba(15, 23, 42, 0.1)'),
        accent: readVar('--chart-accent', '#d4af37'),
        accentFill: readVar('--chart-accent-fill', 'rgba(212, 175, 55, 0.18)'),
        emerald: readVar('--emerald', '#059669'),
        ruby: readVar('--ruby', '#e11d48'),
        sapphire: readVar('--sapphire', '#2563eb'),
        amber: readVar('--amber', '#d97706'),
    };
}

const ChartColors = {
    obsidian: '#091220',
    goldPrimary: '#d4af37',
    goldAccent: '#b45309',
    goldLight: '#fef08a',
    emerald: '#059669',
    ruby: '#e11d48',
    sapphire: '#2563eb',
    violet: '#7c3aed',
    teal: '#0d9488',
    palette: [
        '#d4af37', '#0f172a', '#059669', '#2563eb',
        '#e11d48', '#7c3aed', '#0d9488', '#d97706', '#475569'
    ]
};

window.__detCharts = window.__detCharts || [];

function registerChart(instance, updater) {
    window.__detCharts.push({ instance, updater });
    return instance;
}

window.refreshChartsTheme = function() {
    const t = getThemeChartTokens();
    if (typeof Chart !== 'undefined') {
        Chart.defaults.color = t.text;
    }
    window.__detCharts.forEach(entry => {
        const { instance, updater } = entry;
        if (!instance || !instance.canvas || !document.body.contains(instance.canvas)) return;
        if (instance.options?.plugins?.tooltip) {
            instance.options.plugins.tooltip.backgroundColor = t.tooltipBg;
            instance.options.plugins.tooltip.borderColor = t.accent;
        }
        if (instance.options?.plugins?.legend?.labels) {
            instance.options.plugins.legend.labels.color = t.text;
        }
        if (instance.options?.scales?.x?.ticks) {
            instance.options.scales.x.ticks.color = t.text;
        }
        if (instance.options?.scales?.y) {
            if (instance.options.scales.y.grid) instance.options.scales.y.grid.color = t.grid;
            if (instance.options.scales.y.ticks) instance.options.scales.y.ticks.color = t.text;
        }
        if (typeof updater === 'function') updater(instance, t);
        instance.update('none');
    });
};

if (typeof Chart !== 'undefined') {
    Chart.defaults.font.family = "'Plus Jakarta Sans', -apple-system, sans-serif";
    Chart.defaults.color = getThemeChartTokens().text;
}

function initIncomeVsExpenseChart(canvasId) {
    const canvas = document.getElementById(canvasId);
    if (!canvas) return;

    fetch('/api/charts/income_vs_expense')
        .then(response => response.json())
        .then(data => {
            const t = getThemeChartTokens();
            const ctx = canvas.getContext('2d');
            const chart = new Chart(ctx, {
                type: 'bar',
                data: {
                    labels: data.labels,
                    datasets: [
                        {
                            label: 'Income Inflow',
                            data: data.income,
                            backgroundColor: 'rgba(5, 150, 105, 0.85)',
                            borderColor: t.emerald,
                            borderWidth: 1.5,
                            borderRadius: 8,
                            maxBarThickness: 34
                        },
                        {
                            label: 'Expense Outflow',
                            data: data.expense,
                            backgroundColor: 'rgba(225, 29, 72, 0.85)',
                            borderColor: t.ruby,
                            borderWidth: 1.5,
                            borderRadius: 8,
                            maxBarThickness: 34
                        }
                    ]
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    plugins: {
                        legend: {
                            position: 'top',
                            align: 'end',
                            labels: { color: t.text, usePointStyle: true, pointStyle: 'circle', boxWidth: 8, font: { weight: '600' } }
                        },
                        tooltip: {
                            backgroundColor: t.tooltipBg,
                            borderColor: t.accent,
                            borderWidth: 1,
                            padding: 14,
                            cornerRadius: 10,
                            callbacks: {
                                label: function(context) {
                                    return ' ' + context.dataset.label + ': ' + (window.USER_CURRENCY || '₹') + Number(context.raw).toLocaleString(undefined, {minimumFractionDigits: 2});
                                }
                            }
                        }
                    },
                    scales: {
                        x: { grid: { display: false }, ticks: { color: t.text } },
                        y: {
                            grid: { color: t.grid },
                            ticks: {
                                color: t.text,
                                callback: function(value) { return (window.USER_CURRENCY || '₹') + value.toLocaleString(); }
                            }
                        }
                    }
                }
            });
            registerChart(chart, (inst, tk) => {
                inst.data.datasets[0].borderColor = tk.emerald;
                inst.data.datasets[1].borderColor = tk.ruby;
            });
        })
        .catch(err => console.error('Error loading chart:', err));
}

function initExpenseCategoriesChart(canvasId, month) {
    const canvas = document.getElementById(canvasId);
    if (!canvas) return;

    const url = month ? `/api/charts/expense_categories?month=${month}` : '/api/charts/expense_categories';

    fetch(url)
        .then(response => response.json())
        .then(data => {
            if (!data.labels || data.labels.length === 0) {
                canvas.parentElement.innerHTML = `
                    <div class="empty-state" style="padding: 40px 10px;">
                        <i class="fa-solid fa-chart-pie empty-state-icon"></i>
                        <p style="margin-bottom:0;">No expense records available for this period.</p>
                    </div>`;
                return;
            }
            const t = getThemeChartTokens();
            const palette = [t.accent, t.linePrimary, t.emerald, t.sapphire, t.ruby, '#7c3aed', '#0d9488', '#d97706', '#64748b'];
            const chart = new Chart(canvas.getContext('2d'), {
                type: 'doughnut',
                data: {
                    labels: data.labels,
                    datasets: [{
                        data: data.data,
                        backgroundColor: palette.slice(0, data.labels.length),
                        borderWidth: 2.5,
                        borderColor: t.border,
                        hoverOffset: 8
                    }]
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    cutout: '70%',
                    plugins: {
                        legend: {
                            position: 'bottom',
                            labels: { color: t.text, usePointStyle: true, pointStyle: 'circle', padding: 14 }
                        },
                        tooltip: {
                            backgroundColor: t.tooltipBg,
                            borderColor: t.accent,
                            borderWidth: 1,
                            padding: 14,
                            cornerRadius: 10,
                            callbacks: {
                                label: function(context) {
                                    const total = context.dataset.data.reduce((a, b) => a + b, 0);
                                    const val = context.raw;
                                    const pct = ((val / total) * 100).toFixed(1);
                                    return ` ${context.label}: ${(window.USER_CURRENCY || '₹')}${val.toLocaleString(undefined, {minimumFractionDigits: 2})} (${pct}%)`;
                                }
                            }
                        }
                    }
                }
            });
            registerChart(chart, (inst, tk) => {
                const updatedPalette = [tk.accent, tk.linePrimary, tk.emerald, tk.sapphire, tk.ruby, '#7c3aed', '#0d9488', '#d97706', '#64748b'];
                inst.data.datasets[0].backgroundColor = updatedPalette.slice(0, inst.data.labels.length);
                inst.data.datasets[0].borderColor = tk.border;
            });
        })
        .catch(err => console.error('Error loading doughnut chart:', err));
}

function initSpendingTrendsChart(canvasId, month) {
    const canvas = document.getElementById(canvasId);
    if (!canvas) return;

    const url = month ? `/api/charts/monthly_spending_trends?month=${month}` : '/api/charts/monthly_spending_trends';

    fetch(url)
        .then(response => response.json())
        .then(data => {
            if (!data.labels || data.labels.length === 0) {
                canvas.parentElement.innerHTML = `
                    <div class="empty-state" style="padding: 40px 10px;">
                        <i class="fa-solid fa-arrow-trend-up empty-state-icon"></i>
                        <p style="margin-bottom:0;">No daily trend data available yet.</p>
                    </div>`;
                return;
            }
            const t = getThemeChartTokens();
            const chart = new Chart(canvas.getContext('2d'), {
                type: 'line',
                data: {
                    labels: data.labels,
                    datasets: [{
                        label: 'Daily Outflow',
                        data: data.data,
                        borderColor: t.accent,
                        borderWidth: 2.5,
                        backgroundColor: t.accentFill,
                        fill: true,
                        tension: 0.38,
                        pointBackgroundColor: t.tooltipBg,
                        pointBorderColor: t.accent,
                        pointBorderWidth: 2.5,
                        pointRadius: 4.5
                    }]
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    plugins: {
                        legend: { display: false },
                        tooltip: {
                            backgroundColor: t.tooltipBg,
                            borderColor: t.accent,
                            borderWidth: 1,
                            padding: 12,
                            cornerRadius: 10,
                            callbacks: {
                                label: function(context) {
                                    return ` Outflow: ${(window.USER_CURRENCY || '₹')}${Number(context.raw).toLocaleString(undefined, {minimumFractionDigits: 2})}`;
                                }
                            }
                        }
                    },
                    scales: {
                        x: { grid: { display: false }, ticks: { color: t.text } },
                        y: {
                            grid: { color: t.grid },
                            ticks: {
                                color: t.text,
                                callback: function(value) { return (window.USER_CURRENCY || '₹') + value.toLocaleString(); }
                            }
                        }
                    }
                }
            });
            registerChart(chart, (inst, tk) => {
                inst.data.datasets[0].borderColor = tk.accent;
                inst.data.datasets[0].backgroundColor = tk.accentFill;
                inst.data.datasets[0].pointBackgroundColor = tk.tooltipBg;
                inst.data.datasets[0].pointBorderColor = tk.accent;
            });
        })
        .catch(err => console.error('Error loading trend chart:', err));
}

function initMonthlyComparisonChart(canvasId, periodA, periodB, mode = 'monthly', summaryCanvasId = null) {
    const canvas = document.getElementById(canvasId);
    const summaryCanvas = summaryCanvasId ? document.getElementById(summaryCanvasId) : null;
    if (!canvas && !summaryCanvas) return;

    const url = `/api/charts/period_comparison?mode=${encodeURIComponent(mode)}&period_a=${encodeURIComponent(periodA)}&period_b=${encodeURIComponent(periodB)}`;
    fetch(url)
        .then(r => r.json())
        .then(data => {
            const t = getThemeChartTokens();
            if (summaryCanvas && data.summary_labels) {
                const summaryChart = new Chart(summaryCanvas.getContext('2d'), {
                    type: 'bar',
                    data: {
                        labels: data.summary_labels,
                        datasets: [
                            {
                                label: data.label_a,
                                data: data.summary_a,
                                backgroundColor: 'rgba(37, 99, 235, 0.82)',
                                borderColor: t.sapphire,
                                borderWidth: 1.5,
                                borderRadius: 8,
                                maxBarThickness: 34
                            },
                            {
                                label: data.label_b,
                                data: data.summary_b,
                                backgroundColor: t.accentFill,
                                borderColor: t.accent,
                                borderWidth: 1.5,
                                borderRadius: 8,
                                maxBarThickness: 34
                            }
                        ]
                    },
                    options: {
                        responsive: true,
                        maintainAspectRatio: false,
                        plugins: {
                            legend: { position: 'top', align: 'end', labels: { color: t.text, usePointStyle: true, pointStyle: 'circle', boxWidth: 8, font: { weight: '600' } } },
                            tooltip: {
                                backgroundColor: t.tooltipBg,
                                borderColor: t.accent,
                                borderWidth: 1,
                                padding: 12,
                                cornerRadius: 10,
                                callbacks: {
                                    label: function(context) {
                                        return ` ${context.dataset.label}: ${(window.USER_CURRENCY || '₹')}${Number(context.raw).toLocaleString(undefined, {minimumFractionDigits: 2})}`;
                                    }
                                }
                            }
                        },
                        scales: {
                            x: { grid: { display: false }, ticks: { color: t.text } },
                            y: {
                                grid: { color: t.grid },
                                ticks: { color: t.text, callback: function(value) { return (window.USER_CURRENCY || '₹') + value.toLocaleString(); } }
                            }
                        }
                    }
                });
                registerChart(summaryChart, (inst, tk) => {
                    inst.data.datasets[1].backgroundColor = tk.accentFill;
                    inst.data.datasets[1].borderColor = tk.accent;
                });
            }

            if (!canvas) return;
            if (!data.categories || data.categories.length === 0) {
                canvas.parentElement.innerHTML = `
                    <div class="empty-state" style="padding: 40px 10px;">
                        <i class="fa-solid fa-code-compare empty-state-icon"></i>
                        <p style="margin-bottom:0;">No expense records found for either selected period.</p>
                    </div>`;
                return;
            }
            const compChart = new Chart(canvas.getContext('2d'), {
                type: 'bar',
                data: {
                    labels: data.categories,
                    datasets: [
                        {
                            label: data.label_a,
                            data: data.amounts_a,
                            backgroundColor: t.lineFill,
                            borderColor: t.linePrimary,
                            borderWidth: 1.5,
                            borderRadius: 6,
                            maxBarThickness: 28
                        },
                        {
                            label: data.label_b,
                            data: data.amounts_b,
                            backgroundColor: t.accentFill,
                            borderColor: t.accent,
                            borderWidth: 1.5,
                            borderRadius: 6,
                            maxBarThickness: 28
                        }
                    ]
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    plugins: {
                        legend: {
                            position: 'top',
                            align: 'end',
                            labels: { color: t.text, usePointStyle: true, pointStyle: 'circle', boxWidth: 8, font: { weight: '600' } }
                        },
                        tooltip: {
                            backgroundColor: t.tooltipBg,
                            borderColor: t.accent,
                            borderWidth: 1,
                            padding: 12,
                            cornerRadius: 10,
                            callbacks: {
                                label: function(context) {
                                    return ` ${context.dataset.label}: ${(window.USER_CURRENCY || '₹')}${Number(context.raw).toLocaleString(undefined, {minimumFractionDigits: 2})}`;
                                }
                            }
                        }
                    },
                    scales: {
                        x: { grid: { display: false }, ticks: { color: t.text } },
                        y: {
                            grid: { color: t.grid },
                            ticks: {
                                color: t.text,
                                callback: function(value) { return (window.USER_CURRENCY || '₹') + value.toLocaleString(); }
                            }
                        }
                    }
                }
            });
            registerChart(compChart, (inst, tk) => {
                inst.data.datasets[0].backgroundColor = tk.lineFill;
                inst.data.datasets[0].borderColor = tk.linePrimary;
                inst.data.datasets[1].backgroundColor = tk.accentFill;
                inst.data.datasets[1].borderColor = tk.accent;
            });
        })
        .catch(err => console.error('Error loading comparison chart:', err));
}

function initExpensePredictionChart(canvasId) {
    const canvas = document.getElementById(canvasId);
    if (!canvas) return;

    fetch('/api/charts/expense_prediction')
        .then(r => r.json())
        .then(data => {
            const t = getThemeChartTokens();
            const predChart = new Chart(canvas.getContext('2d'), {
                type: 'line',
                data: {
                    labels: data.labels,
                    datasets: [
                        {
                            label: 'Actual Monthly Expense',
                            data: data.actual,
                            borderColor: t.linePrimary,
                            backgroundColor: t.lineFill,
                            borderWidth: 2.5,
                            fill: true,
                            tension: 0.3,
                            pointRadius: 5,
                            pointBackgroundColor: t.linePrimary
                        },
                        {
                            label: 'Predicted Next Month',
                            data: data.predicted,
                            borderColor: t.accent,
                            backgroundColor: t.accentFill,
                            borderDash: [6, 5],
                            borderWidth: 2.5,
                            fill: false,
                            tension: 0.2,
                            pointRadius: 6,
                            pointBackgroundColor: t.accent,
                            pointBorderColor: t.tooltipBg,
                            pointBorderWidth: 2
                        }
                    ]
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    plugins: {
                        legend: {
                            position: 'top',
                            align: 'end',
                            labels: { color: t.text, usePointStyle: true, pointStyle: 'circle', boxWidth: 8, font: { weight: '600' } }
                        },
                        tooltip: {
                            backgroundColor: t.tooltipBg,
                            borderColor: t.accent,
                            borderWidth: 1,
                            padding: 12,
                            cornerRadius: 10,
                            callbacks: {
                                label: function(context) {
                                    if (context.raw === null) return null;
                                    return ` ${context.dataset.label}: ${(window.USER_CURRENCY || '₹')}${Number(context.raw).toLocaleString(undefined, {minimumFractionDigits: 2})}`;
                                }
                            }
                        }
                    },
                    scales: {
                        x: { grid: { display: false }, ticks: { color: t.text } },
                        y: {
                            grid: { color: t.grid },
                            ticks: {
                                color: t.text,
                                callback: function(value) { return (window.USER_CURRENCY || '₹') + value.toLocaleString(); }
                            }
                        }
                    }
                }
            });
            registerChart(predChart, (inst, tk) => {
                inst.data.datasets[0].borderColor = tk.linePrimary;
                inst.data.datasets[0].backgroundColor = tk.lineFill;
                inst.data.datasets[0].pointBackgroundColor = tk.linePrimary;
                inst.data.datasets[1].borderColor = tk.accent;
                inst.data.datasets[1].backgroundColor = tk.accentFill;
                inst.data.datasets[1].pointBackgroundColor = tk.accent;
                inst.data.datasets[1].pointBorderColor = tk.tooltipBg;
            });
        })
        .catch(err => console.error('Error loading prediction chart:', err));
}
