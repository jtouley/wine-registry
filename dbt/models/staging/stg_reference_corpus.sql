-- Outside wines, every corpus in one shape: Wine Enthusiast reviews, X-Wines and wines seen on Vivino.
select * from {{ staged('corpus') }}
