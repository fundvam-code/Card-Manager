import type {DescriptionSource, PriceResearch} from './api'

const formatRub = new Intl.NumberFormat('ru-RU', {
  style: 'currency', currency: 'RUB', maximumFractionDigits: 0,
})

const messages = {
  disabled: 'Поиск цен ещё не подключён.',
  not_found: 'Нет предложений с подтверждённым совпадением издания и указанной ценой.',
  unavailable: 'Источники цен сейчас недоступны.',
  identity_changed: 'Данные издания или состояние изменились. Ранее найденные цены требуют новой проверки.',
} as const

export function PriceEvidence({prices, heading = 'Цены предложений', showRange = false}: {
  prices: PriceResearch | null; heading?: string; showRange?: boolean;
}) {
  if (!prices) return null
  const amounts = prices.offers.map(offer => offer.price_rub)
  const Heading = showRange ? 'h4' : 'h3'
  return <section className="price-evidence" aria-label={showRange ? heading : 'Найденные цены'}>
    <Heading>{heading}</Heading>
    {prices.status === 'found' ? <>
      {prices.median_rub !== null && <p><strong>
        {prices.offers.length > 1 ? 'Медиана' : 'Найденная цена'} · {formatRub.format(prices.median_rub)}
      </strong></p>}
      {showRange && amounts.length > 1 && <p>
        {`Предложений: ${amounts.length} · ${formatRub.format(Math.min(...amounts))} — ${formatRub.format(Math.max(...amounts))}`}
      </p>}
      <ul>{prices.offers.map(offer => <li key={offer.url}>
        <a href={offer.url} target="_blank" rel="noreferrer">{offer.source}</a>
        {' · ' + formatRub.format(offer.price_rub) + ' · ' + (offer.condition === 'new' ? 'новая' : 'букинистика')}
      </li>)}</ul>
      {prices.checked_on && <p>Дата поиска — {prices.checked_on}</p>}
    </> : <p>{messages[prices.status]}</p>}
  </section>
}


export function DescriptionAttribution({source}: {source: DescriptionSource | null}) {
  if (!source) return null
  return <small className="description-source">Источник описания — {source.url ?
    <a href={source.url} target="_blank" rel="noreferrer">{source.source}</a> : source.source}
  </small>
}
