"""
Parser de feed RSS da Defesa Civil SC.
Responsável por fazer download, parsing e normalização de alertas.
"""

import xml.etree.ElementTree as ET
import urllib.request
from typing import List, Dict, Tuple, Optional, Set
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from .constants import (
    FEED_URL,
    POLL_INTERVAL_DIVISOR,
    DEFAULT_INTERVAL_MINUTES,
    MIN_INTERVAL_MINUTES,
    MAX_INTERVAL_MINUTES,
)


def parse_pub_date(pub_date: str) -> Optional[datetime]:
    """Converte pubDate RFC 2822 para datetime UTC; retorna None se inválida."""
    if not pub_date or not isinstance(pub_date, str):
        return None
    try:
        parsed = parsedate_to_datetime(pub_date)
        if parsed is None:
            return None
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError, AttributeError, IndexError):
        return None


def sort_by_pub_date(items: List, get_date, newest_first: bool = True) -> List:
    """Ordena de forma estável por data, mantendo datas inválidas no final."""
    valid = []
    invalid = []
    for item in items:
        parsed = parse_pub_date(get_date(item))
        if parsed is None:
            invalid.append(item)
        else:
            valid.append((parsed, item))
    valid.sort(key=lambda pair: pair[0], reverse=newest_first)
    return [item for _, item in valid] + invalid


class RSSParser:
    """Parser do feed RSS da Defesa Civil SC."""
    
    # Namespaces do feed
    NAMESPACES = {
        "content": "http://purl.org/rss/1.0/modules/content/",
        "dc": "http://purl.org/dc/elements/1.1/",
        "sy": "http://purl.org/rss/1.0/modules/syndication/"
    }
    
    def __init__(
        self,
        timeout_seconds: int = 30,
        custom_url: Optional[str] = None,
        interval_minutes: Optional[int] = None
    ):
        """
        Inicializa o parser RSS.
        
        Args:
            timeout_seconds: Timeout para requisição HTTP
            custom_url: URL customizada do feed (opcional, para testes)
            interval_minutes: Intervalo fixo de polling em minutos. Se None ou 0,
                              usa 1/4 do período informado pelo feed.
        """
        self.timeout_seconds = timeout_seconds
        self.feed_url = custom_url or FEED_URL
        self.interval_minutes = interval_minutes
        self.last_document: Optional[bytes] = None
        self.last_items: List[Dict] = []
        self.last_new_items: List[Dict] = []
        self.last_seen_guids: Set[str] = set()
    
    def fetch_feed(self) -> bytes:
        """
        Faz download do feed RSS.
        
        Returns:
            Conteúdo XML do feed em bytes
            
        Raises:
            Exception: Se falhar o download
        """
        req = urllib.request.Request(
            self.feed_url,
            headers={"User-Agent": "Defesa-Civil-SC-Meshtastic/1.0"}
        )
        
        with urllib.request.urlopen(req, timeout=self.timeout_seconds) as response:
            return response.read()
    
    def parse_update_interval(self, root: ET.Element) -> Tuple[Optional[str], int, int]:
        """
        Extrai intervalo de atualização do feed RSS.
        
        A nova estratégia é consultar o feed a cada 1/4 do período informado
        pelo feed, ou respeitar um intervalo explícito configurado.
        
        Returns:
            Tupla (period, frequency, minutes_to_wait)
        """
        period = root.findtext(
            ".//sy:updatePeriod",
            default="",
            namespaces=self.NAMESPACES
        ).strip().lower()
        
        frequency_raw = root.findtext(
            ".//sy:updateFrequency",
            default="1",
            namespaces=self.NAMESPACES
        ).strip()
        
        try:
            frequency = int(frequency_raw)
            if frequency < 1:
                frequency = 1
        except Exception:
            frequency = 1
        
        # Intervalo explícito sobrescreve o cálculo do feed
        if self.interval_minutes:
            minutes = self.interval_minutes
        else:
            # 1/4 do período informado pelo feed
            period_minutes = {
                "hourly": 60,
                "daily": 1440,
                "weekly": 10080,
                "monthly": 43200,
            }.get(period)
            
            if period_minutes is not None:
                minutes = period_minutes / POLL_INTERVAL_DIVISOR
            else:
                minutes = DEFAULT_INTERVAL_MINUTES
        
        # Garantir limites mínimo e máximo
        minutes = int(minutes)
        if minutes < MIN_INTERVAL_MINUTES:
            minutes = MIN_INTERVAL_MINUTES
        if minutes > MAX_INTERVAL_MINUTES:
            minutes = MAX_INTERVAL_MINUTES
        
        return period or None, frequency, minutes
    
    def parse_feed(self, xml_bytes: bytes) -> Tuple[List[Dict], Optional[str], int, int]:
        """
        Faz parsing do feed RSS e extrai alertas.
        
        Mantém o último documento XML e os últimos itens recebidos
        nos atributos `last_document` e `last_items`.
        
        Args:
            xml_bytes: Conteúdo XML do feed em bytes
            
        Returns:
            Tupla (items, period, frequency, minutes)
        """
        self.last_document = xml_bytes
        root = ET.fromstring(xml_bytes)
        
        update_period, update_frequency, interval_minutes = self.parse_update_interval(root)
        
        items = []
        
        for item in root.findall(".//channel/item"):
            title = item.findtext("title", default="").strip()
            guid = item.findtext("guid", default="").strip()
            link = item.findtext("link", default="").strip()
            pub_date = item.findtext("pubDate", default="").strip()
            
            # Conteúdo HTML do alerta
            content_encoded = item.findtext(
                "content:encoded",
                default="",
                namespaces=self.NAMESPACES
            )
            
            # GUID é identificador único
            if not guid:
                guid = link or title
            
            alert = {
                "guid": guid,
                "title": title,
                "content": content_encoded,
                "link": link,
                "pub_date": pub_date,
                "seen_at": datetime.now().isoformat(timespec="seconds")
            }
            
            items.append(alert)

        items = sort_by_pub_date(items, lambda item: item.get("pub_date"), newest_first=True)

        self.last_items = items
        self.last_new_items = [
            item for item in items
            if item.get("guid") and item.get("guid") not in self.last_seen_guids
        ]
        self.last_seen_guids.update(
            item.get("guid", "") for item in items if item.get("guid")
        )
        
        return items, update_period, update_frequency, interval_minutes
    
    def parse_and_fetch(self) -> Tuple[List[Dict], Optional[str], int, int]:
        """
        Faz fetch do feed e retorna alertas parseados.
        
        Mantém o último documento XML e os últimos itens recebidos
        nos atributos `last_document` e `last_items`.
        
        Returns:
            Tupla (items, period, frequency, minutes)
            
        Raises:
            Exception: Se falhar o fetch ou parsing
        """
        xml_bytes = self.fetch_feed()
        return self.parse_feed(xml_bytes)
    
    def get_new_items(self) -> List[Dict]:
        """
        Retorna itens do último documento que ainda não foram vistos.
        
        Returns:
            Lista de alertas novos desde a última chamada de parse_and_fetch.
        """
        return self.last_new_items
