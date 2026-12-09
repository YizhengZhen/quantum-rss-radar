// Main application for Quantum RSS Radar Jekyll site
// Alpine.js reactive data and functionality
// 'category' has been removed — source colour tags and direction labels are used instead.

function app() {
    return {
        // Data
        searchQuery: '',
        selectedSource: '',
        selectedDirection: '',
        showOnlyRecommended: false,
        sortBy: 'personalized',
        showCalendar: false,
        selectedDate: '',
        theme: localStorage.getItem('theme') || 'light',

        // Papers data
        allPapers: [],
        sources: {},
        directions: {},
        apiLoading: false,
        apiError: '',
        apiNotice: '',
        apiUnavailable: false,
        authRequired: false,
        authUsername: '',
        authPassword: '',
        feedbackBusy: false,

        // Quarterly view data (pages/quarterly.html)
        quarterlyTab: 'preprints',
        quarterlyPreprints: [],
        quarterlyPublications: [],
        quarterlyWindowStart: '',
        quarterlyGenerated: '',

        // Computed properties
        get filteredPapers() {
            let papers = [...this.allPapers];

            // Apply filters
            if (this.selectedSource) {
                papers = papers.filter(p => p.source === this.selectedSource);
            }

            if (this.selectedDirection) {
                papers = papers.filter(p => p.direction === this.selectedDirection);
            }

            if (this.showOnlyRecommended) {
                papers = papers.filter(p => p.recommended);
            }

            if (this.selectedDate) {
                papers = papers.filter(p => this.matchDate(p.published_date, this.selectedDate));
            }

            if (this.searchQuery) {
                const query = this.searchQuery.toLowerCase();
                papers = papers.filter(p =>
                    p.title.toLowerCase().includes(query) ||
                    p.authors.some(a => a.toLowerCase().includes(query)) ||
                    (p.abstract && p.abstract.toLowerCase().includes(query)) ||
                    (p.analysis && p.analysis.tldr && p.analysis.tldr.toLowerCase().includes(query))
                );
            }

            // Apply sorting
            papers.sort((a, b) => {
                switch (this.sortBy) {
                    case 'score':
                        return b.score - a.score;
                    case 'personalized':
                        return (b.personalized_score ?? b.score) - (a.personalized_score ?? a.score);
                    case 'date':
                        return new Date(b.date) - new Date(a.date);
                    case 'title':
                        return a.title.localeCompare(b.title);
                    default:
                        return b.score - a.score;
                }
            });

            return papers;
        },

        get recommendedPapers() {
            return this.filteredPapers.filter(p => p.recommended);
        },

        // Bookmarks
        get bookmarks() {
            return JSON.parse(localStorage.getItem('quantumRssBookmarks') || '[]');
        },

        // Modal
        modalOpen: false,
        modalPaper: null,

        // Initialization
        async init() {
            // Load papers data from Jekyll data files
            if (window.siteData && window.siteData.papers) {
                this.allPapers = window.siteData.papers.papers || [];
                this.sources = window.siteData.papers.sources || {};
                this.directions = window.siteData.papers.directions || {};
            }

            // Load quarterly view data (if present)
            if (window.quarterlyData) {
                this.quarterlyPreprints = window.quarterlyData.preprints || [];
                this.quarterlyPublications = window.quarterlyData.publications || [];
                this.quarterlyWindowStart = window.quarterlyData.window_start || '';
                this.quarterlyGenerated = window.quarterlyData.generated || '';
            }

            await this.loadPapers();

            // Set initial theme
            document.documentElement.setAttribute('data-theme', this.theme);

            console.log(`Loaded ${this.allPapers.length} papers`);
        },

        async loadPapers() {
            this.apiLoading = true;
            this.apiError = '';
            try {
                const response = await fetch('/api/papers?sort=' + encodeURIComponent(this.sortBy));
                if (response.status === 401) {
                    this.authRequired = true;
                    return;
                }
                if (response.status === 404) {
                    this.apiUnavailable = true;
                    this.apiNotice = 'Feedback is unavailable on this read-only static copy.';
                    return;
                }
                if (!response.ok) {
                    throw new Error(`Paper API returned HTTP ${response.status}`);
                }
                const data = await response.json();
                this.allPapers = data.papers || [];
                this.sources = data.sources || {};
                this.directions = data.directions || {};
                this.apiUnavailable = false;
                this.apiNotice = '';
                if (this.modalPaper) {
                    this.modalPaper = this.allPapers.find(paper => paper.id === this.modalPaper.id) || this.modalPaper;
                }
            } catch (error) {
                this.apiError = `Could not load papers: ${error.message}`;
            } finally {
                this.apiLoading = false;
            }
        },

        async login() {
            this.apiError = '';
            try {
                const response = await fetch('/api/login', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({
                        username: this.authUsername,
                        password: this.authPassword
                    })
                });
                if (!response.ok) {
                    throw new Error(response.status === 401 ? 'Incorrect username or password' : `Login failed (HTTP ${response.status})`);
                }
                this.authPassword = '';
                this.authRequired = false;
                await this.loadPapers();
            } catch (error) {
                this.apiError = error.message;
            }
        },

        async setFeedback(paper, vote) {
            if (this.feedbackBusy || this.apiLoading || this.apiUnavailable || this.authRequired) return;
            this.feedbackBusy = true;
            this.apiError = '';
            try {
                const isSameVote = paper.feedback_vote === vote;
                const response = await fetch(`/api/papers/${encodeURIComponent(paper.id)}/feedback`, {
                    method: isSameVote ? 'DELETE' : 'PUT',
                    headers: isSameVote ? {} : {'Content-Type': 'application/json'},
                    body: isSameVote ? undefined : JSON.stringify({vote})
                });
                if (response.status === 401) {
                    this.authRequired = true;
                    return;
                }
                if (!response.ok) {
                    throw new Error(`Feedback request failed (HTTP ${response.status})`);
                }
                await this.loadPapers();
            } catch (error) {
                this.apiError = error.message;
            } finally {
                this.feedbackBusy = false;
            }
        },

        dimensionLabel(key) {
            return ({
                topic_match: 'Research topic match',
                method_fit: 'Method and theory fit',
                results_value: 'Value of results',
                novelty: 'Novelty and contribution',
                transferability: 'Transferability'
            })[key] || key;
        },

        // Theme toggle
        toggleTheme() {
            this.theme = this.theme === 'light' ? 'dark' : 'light';
            document.documentElement.setAttribute('data-theme', this.theme);
            localStorage.setItem('theme', this.theme);
        },

        // Calendar functions
        toggleCalendar() {
            this.showCalendar = !this.showCalendar;
        },

        filterByDate() {
            this.filterPapers();
        },

        setDate(range) {
            const today = new Date();

            switch(range) {
                case 'today':
                    this.selectedDate = today.toISOString().split('T')[0];
                    break;
                case 'yesterday':
                    const yesterday = new Date(today);
                    yesterday.setDate(yesterday.getDate() - 1);
                    this.selectedDate = yesterday.toISOString().split('T')[0];
                    break;
                case 'last_3_days':
                    const threeDaysAgo = new Date(today);
                    threeDaysAgo.setDate(threeDaysAgo.getDate() - 3);
                    this.selectedDate = threeDaysAgo.toISOString().split('T')[0];
                    break;
                case 'last_7_days':
                    const weekAgo = new Date(today);
                    weekAgo.setDate(weekAgo.getDate() - 7);
                    this.selectedDate = weekAgo.toISOString().split('T')[0];
                    break;
                case 'this_month':
                    this.selectedDate = today.toISOString().slice(0, 7);
                    break;
                case '':
                    this.selectedDate = '';
                    break;
            }

            this.filterByDate();
        },

        // Paper filtering and sorting
        filterPapers() {
            // Reactivity handled by computed properties
        },

        sortPapers() {
            // Reactivity handled by computed properties
        },

        // Improved date filtering logic
        matchDate(paperDate, filterDate) {
            if (!filterDate) return true;

            const paperDateObj = new Date(paperDate);
            const filterDateObj = new Date(filterDate);

            // Check if filterDate is just YYYY-MM (month)
            if (filterDate.length === 7 && filterDate[4] === '-' && filterDate[6] === '-') {
                // Month filter: compare year and month
                return paperDateObj.getFullYear() === filterDateObj.getFullYear() &&
                       paperDateObj.getMonth() === filterDateObj.getMonth();
            }

            // Check if filterDate is YYYY-MM-DD (full date)
            if (filterDate.length === 10 && filterDate[4] === '-' && filterDate[7] === '-') {
                // Full date filter
                return paperDateObj.toISOString().split('T')[0] === filterDate;
            }

            // Default: try string contains
            return paperDate.includes(filterDate);
        },

        // Source tag helpers — uses per-paper source_display_name / source_color
        // (set by data_exporter.py from feed-level config, falling back to source-level)
        getSourceName(paper) {
            return paper.source_display_name || paper.source || 'Other';
        },

        sourceStyle(paper) {
            const color = paper.source_color || '#757575';
            return {
                'background-color': `${color}20`,
                'color': color,
                'border': `1px solid ${color}`
            };
        },

        // Date formatting
        formatDate(dateString) {
            if (!dateString) return 'Unknown';
            const date = new Date(dateString);
            return date.toLocaleDateString('en-US', {
                year: 'numeric',
                month: 'short',
                day: 'numeric'
            });
        },

        // Bookmark functions
        isBookmarked(paper) {
            return this.bookmarks.includes(paper.id);
        },

        toggleBookmark(paper) {
            let bookmarks = this.bookmarks;
            const index = bookmarks.indexOf(paper.id);

            if (index === -1) {
                bookmarks.push(paper.id);
            } else {
                bookmarks.splice(index, 1);
            }

            localStorage.setItem('quantumRssBookmarks', JSON.stringify(bookmarks));

            // Force Alpine.js to re-evaluate
            this.bookmarks = bookmarks;
        },

        // Modal functions
        openModal(paper) {
            this.modalPaper = paper;
            this.modalOpen = true;
            document.body.style.overflow = 'hidden';
        },

        closeModal() {
            this.modalOpen = false;
            this.modalPaper = null;
            document.body.style.overflow = '';
        },

        // Helper for external links
        openLink(url) {
            window.open(url, '_blank');
        }
    };
}

// Initialize when DOM is loaded
document.addEventListener('DOMContentLoaded', function() {
    // Data is embedded directly in the HTML page via Jekyll Liquid tags
    if (!window.siteData) {
        window.siteData = { papers: { papers: [], sources: {}, directions: {}, stats: {} } };
    }

    // Bookmark initialization
    function initBookmarks() {
        const bookmarks = JSON.parse(localStorage.getItem('quantumRssBookmarks') || '[]');

        // Update bookmark button states
        document.querySelectorAll('.bookmark-btn, .bookmark-btn-small').forEach(button => {
            const paperId = button.getAttribute('data-paper-id');
            if (paperId) {
                const isBookmarked = bookmarks.includes(paperId);
                const icon = button.querySelector('i');
                if (icon) {
                    icon.className = isBookmarked ? 'fas fa-bookmark' : 'far fa-bookmark';
                    icon.style.color = isBookmarked ? '#4A90E2' : '';
                    button.title = isBookmarked ? 'Remove bookmark' : 'Bookmark paper';
                }
            }
        });
    }

    initBookmarks();

    // Theme initialization
    (function() {
        const theme = localStorage.getItem('theme') || 'light';
        document.documentElement.setAttribute('data-theme', theme);
    })();

    // Calendar date input - set max to today
    const dateInput = document.querySelector('input[type="date"]');
    if (dateInput) {
        const today = new Date().toISOString().split('T')[0];
        dateInput.max = today;
    }
});

// Export for module usage (if needed)
if (typeof module !== 'undefined' && module.exports) {
    module.exports = { app };
}
