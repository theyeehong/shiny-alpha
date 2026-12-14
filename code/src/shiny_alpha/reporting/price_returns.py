"""Capital-independent overnight price returns, separate from portfolio accounts."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
import csv
import json
import math
from pathlib import Path

from shiny_alpha.core.locking import exclusive_lock
from shiny_alpha.core.settings import ProcessingSettings
from shiny_alpha.data.ingestion import checksum,write_json,utc_now
from shiny_alpha.data.storage.engine import duckdb_module,processing_config,literal
from shiny_alpha.research.readiness import check_files

FILES=('price_returns.csv','price_returns.json')
SOURCE_FILES=('manifest.json','targets.csv','equity.csv','decisions.csv')
DESCRIPTION=('Split-adjusted next-open / previous-close price returns. Positive scheduled basket weights are normalized to 100%. '
    'Compounded by exit month/year. Ignores account capital, share quantities, affordability/rejections, fees, slippage, cash reserves and distributions/dividends. '
    'This is theoretical price exposure, not a realizable portfolio or a gross total-return calculation.')


@dataclass
class PriceCalendar:
    rows:list
    monthly:dict
    annual:dict
    metadata:dict


def calendar_from_rows(rows,metadata=None):
    months,years={},{}
    previous=None
    for row in rows:
        day,entry,value=row['date'],row['entry_date'],row['return']
        if entry>=day or (previous is not None and day<=previous) or not math.isfinite(value) or value<=-1:
            raise ValueError('Invalid price-return dates or nonpositive growth factor.')
        key=(day.year,day.month)
        months[key]=(1+months.get(key,0))*(1+value)-1
        years[day.year]=(1+years.get(day.year,0))*(1+value)-1
        previous=day
    return PriceCalendar(rows,months,years,metadata or {})


def calculate_overnight_prices(sessions,plans,prices):
    if len(sessions)<2 or sessions!=sorted(set(sessions)):
        raise ValueError('Price-return calendar needs unique ordered saved sessions.')
    if set(plans)-set(sessions[:-1]):
        raise ValueError('Closing targets fall outside the paired saved interval.')
    result=[]
    for entry,exit_day in zip(sessions,sessions[1:]):
        if entry not in plans:
            raise ValueError(f'Missing scheduled basket for {entry}; filled orders cannot reconstruct unfunded targets.')
        weights=plans[entry]
        if any(not math.isfinite(w) or w<0 for w in weights.values()) or sum(weights.values())>1+1e-8:
            raise ValueError('Invalid scheduled basket weights.')
        total=sum(weights.values())
        value=0.0
        for ticker,weight in weights.items():
            if weight==0:
                continue
            prior=prices.get((ticker,entry))
            current=prices.get((ticker,exit_day))
            if prior is None or current is None:
                raise ValueError(f'Missing price-return observations for {ticker}: {entry} to {exit_day}.')
            close,op=prior[1],current[0]
            if close is None or op is None or not math.isfinite(close) or not math.isfinite(op) or min(close,op)<=0:
                raise ValueError('Price returns require finite positive split-adjusted open/close prices.')
            value+=(weight/total)*(op/close-1)
        result.append({'entry_date':entry,'date':exit_day,'return':value})
    return calendar_from_rows(result)


def _source_hashes(folder):
    return {name:checksum(folder/name) for name in SOURCE_FILES}


def load_price_calendar(folder,series_folder=None):
    folder=Path(folder)
    base=Path(series_folder) if series_folder else folder
    if not (base/FILES[1]).is_file():
        return None
    meta=json.loads((base/FILES[1]).read_text())
    if meta.get('schema_version')!=1 or meta.get('calculation')!='overnight_price_only':
        raise ValueError('Unsupported price-return calendar schema.')
    if meta.get('source_hashes')!=_source_hashes(folder) or checksum(base/FILES[0])!=meta['csv_sha256']:
        raise ValueError('Price-return inputs or sidecar changed; rebuild the calendar after reviewing the saved inputs.')
    with (base/FILES[0]).open(encoding='utf-8',newline='') as stream:
        rows=[{'date':date.fromisoformat(row['date']),'entry_date':date.fromisoformat(row['entry_date']),
               'return':float(row['return'])} for row in csv.DictReader(stream)]
    if len(rows)!=meta['observations']:
        raise ValueError('Price-return observation count changed.')
    return calendar_from_rows(rows,meta)


def ensure_price_calendar(paths,folder,*,output=None,force=False,emit=lambda _:None):
    folder=Path(folder).resolve()
    manifest=json.loads((folder/'manifest.json').read_text())
    if manifest.get('execution_model')!='close_to_open':
        return None
    if manifest.get('status')!='complete':
        raise ValueError('Price-return calendars require a completed backtest.')
    base=Path(output).resolve() if output else folder
    base.mkdir(parents=True,exist_ok=True)
    with exclusive_lock(base/'.price_returns.lock'):
        if not force and (base/FILES[1]).is_file():
            return load_price_calendar(folder,base)
        source_hashes=_source_hashes(folder)
        config=manifest['configuration']
        tickers=set(config.get('tickers',[]))
        if config.get('universe')!='funds' or not tickers:
            raise ValueError('This return calculator requires an explicit overnight fund basket.')
        plans={}
        with (folder/'targets.csv').open(encoding='utf-8-sig',newline='') as stream:
            for row in csv.DictReader(stream):
                day=date.fromisoformat(row['decision_date'])
                ticker=row['ticker']
                if ticker not in tickers or row.get('execution_session')!='close' or row['execution_date']!=row['decision_date']:
                    raise ValueError('Invalid scheduled overnight target identity or session.')
                weights=plans.setdefault(day,{})
                if ticker in weights:
                    raise ValueError('Duplicate scheduled target.')
                weights[ticker]=float(row['weight'])
        with (folder/'decisions.csv').open(encoding='utf-8-sig',newline='') as stream:
            for row in csv.DictReader(stream):
                if int(row['selected_count'])==0:
                    plans.setdefault(date.fromisoformat(row['decision_date']),{})
        with (folder/'equity.csv').open(encoding='utf-8-sig',newline='') as stream:
            sessions=[date.fromisoformat(row['date']) for row in csv.DictReader(stream)]
        root=(paths.data/'normalized/sharadar').resolve()
        normalized=(root/manifest['source_run_id']/manifest['normalization_id']/'manifest.json').resolve()
        if not normalized.is_relative_to(root):
            raise ValueError('Out-of-scope normalization path.')
        if checksum(normalized)!=manifest['normalized_manifest_sha256']:
            raise ValueError('The experiment normalization manifest changed.')
        normalized_info=json.loads(normalized.read_text())
        emit('Building capital-independent price returns from local fund data')
        check_files(normalized.parent,{'tables':{'funds':normalized_info['tables']['funds']}},True)
        settings=ProcessingSettings.load(paths)
        options=processing_config(settings.memory_limit,settings.threads,base/'.price_returns_spill')
        options.update(autoload_known_extensions='false',autoinstall_known_extensions='false')
        connection=duckdb_module().connect(config=options)
        try:
            pattern=(normalized.parent/'funds/**/*.parquet').as_posix()
            marks=','.join('?' for _ in tickers)
            rows=connection.execute(f'SELECT ticker,date,open,close FROM read_parquet({literal(pattern)},hive_partitioning=true) '
                f'WHERE ticker IN ({marks}) AND date BETWEEN ? AND ? ORDER BY ticker,date',
                [*sorted(tickers),sessions[0],sessions[-1]]).fetchall()
        finally:
            connection.close()
        prices={}
        for ticker,day,op,cl in rows:
            if (ticker,day) in prices:
                raise ValueError('Duplicate source fund price.')
            prices[ticker,day]=(op,cl)
        result=calculate_overnight_prices(sessions,plans,prices)
        if _source_hashes(folder)!=source_hashes or checksum(normalized)!=manifest['normalized_manifest_sha256']:
            raise ValueError('Saved inputs changed while building price returns.')
        temporary=base/(FILES[0]+'.tmp')
        with temporary.open('w',encoding='utf-8',newline='') as stream:
            writer=csv.DictWriter(stream,fieldnames=['entry_date','date','return'])
            writer.writeheader()
            writer.writerows(result.rows)
        temporary.replace(base/FILES[0])
        meta={'schema_version':1,'calculation':'overnight_price_only','created_at':utc_now(),'description':DESCRIPTION,
              'source_hashes':source_hashes,'normalized_manifest_sha256':manifest['normalized_manifest_sha256'],
              'observations':len(result.rows),'csv_sha256':checksum(base/FILES[0])}
        write_json(base/FILES[1],meta)
        return load_price_calendar(folder,base)
