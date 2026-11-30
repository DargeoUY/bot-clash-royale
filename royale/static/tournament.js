const refresh = document.querySelector("[data-tournament-refresh]");
if (refresh) setTimeout(() => window.location.reload(), Number(refresh.dataset.tournamentRefresh) * 1000);
