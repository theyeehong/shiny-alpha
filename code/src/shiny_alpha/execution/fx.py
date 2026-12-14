"""Dated local FX reference inputs for exact foreign-currency merger receipts."""
from bisect import bisect_right
import csv
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from shiny_alpha.backtest.models import BacktestDataError

CASH_CURRENCIES={'acquisitioncashcad':'CAD','acquisitioncasheur':'EUR','acquisitioncashgbp':'GBP',
                 'acquisitioncashhkd':'HKD','acquisitioncashsgd':'SGD','acquisitiondefaultcasheur':'EUR'}


@dataclass(frozen=True)
class FXRate:
    date: date
    currency: str
    usd_per_unit: Decimal
    evidence: str
    available_date: date | None = None


class FXBook:
    def __init__(self,rates=()):
        self.rates={}
        for rate in rates:
            key=(rate.currency,rate.date)
            if (key in self.rates or rate.currency not in set(CASH_CURRENCIES.values())
                    or not rate.usd_per_unit.is_finite() or rate.usd_per_unit<=0 or not rate.evidence.startswith('https://')
                    or (rate.available_date is not None and rate.available_date<rate.date)):
                raise ValueError('FX requires unique currency/date, positive USD per foreign unit and HTTPS evidence.')
            self.rates[key]=rate
        self.dates={currency:sorted(day for cur,day in self.rates if cur==currency) for currency in CASH_CURRENCIES.values()}

    def rate(self,currency,day):
        dates=self.dates.get(currency,[])
        index=bisect_right(dates,day)-1
        while index>=0 and (self.rates[(currency,dates[index])].available_date or dates[index])>day:
            index-=1
        if index<0 or (day-dates[index]).days>7:
            raise BacktestDataError(f'Missing historical {currency}/USD reference on or within seven days before {day}; supply data/reference/fx_usd.csv. Future FX or current broker FX was not substituted.')
        return self.rates[(currency,dates[index])]

    @classmethod
    def load(cls,path):
        if path is None or not Path(path).is_file():
            return cls()
        with Path(path).open(encoding='utf-8-sig',newline='') as stream:
            reader=csv.DictReader(stream)
            if set(reader.fieldnames or [])!={'date','currency','usd_per_unit','evidence','available_date'}:
                raise ValueError('FX CSV columns must be date,currency,usd_per_unit,evidence,available_date.')
            return cls(FXRate(date.fromisoformat(row['date']),row['currency'],Decimal(row['usd_per_unit']),row['evidence'],date.fromisoformat(row['available_date'])) for row in reader)

    def resolve(self,events):
        events=list(events)
        alternatives={'acquisitiondefaultcasheur','acquisitionalternativecommon','acquisitionalternativewarrant'}
        defaults={(item.ticker,item.date) for item in events if item.action in alternatives}
        for ticker,day in defaults:
            package=[item for item in events if item.ticker==ticker and item.date==day and item.action in alternatives]
            if len(package)!=3 or {item.action for item in package}!=alternatives:
                raise BacktestDataError(f'Incomplete default/alternative acquisition package for {ticker} on {day}.')
            events=[item for item in events if item not in package or item.action=='acquisitiondefaultcasheur']
        result=[]
        for item in events:
            currency=CASH_CURRENCIES.get(item.action)
            if currency:
                if any(other.ticker==item.ticker and other.date==item.date and other.action in {'acquisitioncash','acquisitioncashusd'} for other in events):
                    raise BacktestDataError('Overlapping USD and foreign acquisition cash requires a reviewed complete package; cash was not added twice.')
                value=Decimal(str(item.value))
                if not value.is_finite() or value<0:
                    raise BacktestDataError('Foreign acquisition cash must be finite and nonnegative.')
                rate=self.rate(currency,item.date)
                reason=(f'FX research scenario: source {item.action} {value} {currency}/target unit; '
                        f'{rate.usd_per_unit} USD/{currency} reference dated {rate.date}, available {rate.available_date or rate.date}; {rate.evidence}. '
                        'Passive no-election default route where alternatives exist; actual broker conversion/payment lags are not reconstructed. '+item.reason)
                item=replace(item,action='acquisitioncash',value=float(value*rate.usd_per_unit),reason=reason)
            result.append(item)
        return result
