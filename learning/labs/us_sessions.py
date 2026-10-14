"""Frozen NYSE core-session calendar for the offline lab, reviewed through 2028.

Hours: https://www.nyse.com/markets/hours-calendars . Unknown years fail closed.
Full closure on 2025-01-09 follows the NYSE/ICE national-day-of-mourning notice.
"""
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

NY = ZoneInfo('America/New_York')
CALENDAR_VERSION = 'nyse-core-2020-2028-v1'


def _nth(year, month, weekday, n):
    start = date(year,month,1)
    return start+timedelta(days=(weekday-start.weekday())%7+7*(n-1))


def _observed(day):
    return day+timedelta(days=-1 if day.weekday()==5 else 1 if day.weekday()==6 else 0)


def _easter(year):
    a,b,c = year%19,year//100,year%100
    d,e = b//4,b%4
    f = (b+8)//25
    g = (b-f+1)//3
    h = (19*a+b-d-g+15)%30
    i,k = c//4,c%4
    l = (32+2*e+2*i-h-k)%7
    m = (a+11*h+22*l)//451
    return date(year,(h+l-7*m+114)//31,(h+l-7*m+114)%31+1)


@lru_cache(maxsize=16)
def holidays(year):
    if not 2020<=year<=2028:
        raise ValueError('Calendar year not reviewed; extend the frozen calendar before running ORB')
    memorial = date(year,5,31)
    memorial -= timedelta(days=memorial.weekday())
    days = {_nth(year,1,0,3),_nth(year,2,0,3),_easter(year)-timedelta(days=2),memorial,
            _observed(date(year,7,4)),_nth(year,9,0,1),_nth(year,11,3,4),_observed(date(year,12,25))}
    new_year = date(year,1,1)
    # NYSE does not move Saturday New Year's Day into the preceding year-end Friday.
    if new_year.weekday()!=5:
        days.add(_observed(new_year))
    if year>=2022:
        days.add(_observed(date(year,6,19)))
    if year==2025:
        days.add(date(2025,1,9))
    return frozenset(days)


def session_bounds(day):
    if day in holidays(day.year) or day.weekday()>=5:
        return None
    early = (day==_nth(day.year,11,3,4)+timedelta(days=1)
             or (day.month,day.day) in ((7,3),(12,24)))
    opening = datetime.combine(day,time(9,30),NY)
    range_close = datetime.combine(day,time(9,45),NY)
    closing = datetime.combine(day,time(13 if early else 16,0),NY)
    return tuple(int(t.timestamp()*1000) for t in (opening,range_close,closing))
