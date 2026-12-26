"""
Gerenciador de estado persistente para o integrador Defesa Civil SC - Meshtastic.
Responsável por carregar, salvar e gerenciar estado em arquivo JSON.
"""

import json
import os
import sys
import tempfile
from pathlib import Path
from datetime import datetime
from typing import Dict, List, Optional

# Imports de core - caminho relativo correto
PROJECT_ROOT = Path(__file__).parent.parent.parent.parent  # standalone-meshtastic/src/../../..
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
from core import State, Alert
from core.rss_parser import sort_by_pub_date


class StateManager:
    """Gerencia persistência de estado em JSON usando a dataclass State."""
    
    def __init__(self, file_path: str, max_history: Optional[int] = None):
        """
        Inicializa o gerenciador de estado.
        
        Args:
            file_path: Caminho do arquivo JSON para persistir estado
        """
        self.file_path = Path(file_path)
        self.max_history = max_history
        self.state = self._load()
        self._normalize_alerts()

    def _normalize_alerts(self) -> None:
        """Ordena o histórico do mais recente para o mais antigo, sem GUIDs duplicados."""
        seen = set()
        unique = []
        for alert in self.state.alerts:
            if alert.guid in seen:
                continue
            seen.add(alert.guid)
            unique.append(alert)
        unique = sort_by_pub_date(unique, lambda alert: alert.pub_date, newest_first=True)
        if self.max_history is not None:
            unique = unique[:self.max_history]
        self.state.alerts = unique
    
    def _load(self) -> State:
        """Carrega estado do arquivo JSON ou retorna estado vazio."""
        if not self.file_path.exists():
            return State()
        
        try:
            with open(self.file_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                # Validar estrutura mínima
                if "sent_guids" not in data or "alerts" not in data:
                    return State()
                return State.from_dict(data)
        except Exception as e:
            print(f"Erro ao carregar estado: {e}. Criando novo estado.")
            return State()
    
    def save(self) -> bool:
        """
        Salva estado em arquivo JSON de forma atômica.
        
        Returns:
            True se salvo com sucesso, False caso contrário
        """
        try:
            self.state.last_updated = datetime.now().isoformat(timespec="seconds")
            self.file_path.parent.mkdir(parents=True, exist_ok=True)
            
            # Salvar em arquivo temporário e mover para destino final
            temp_fd, temp_path = tempfile.mkstemp(
                dir=self.file_path.parent, suffix=".tmp"
            )
            try:
                with os.fdopen(temp_fd, "w", encoding="utf-8") as f:
                    json.dump(self.state.to_dict(), f, ensure_ascii=False, indent=2)
                os.replace(temp_path, self.file_path)
            except Exception:
                if os.path.exists(temp_path):
                    os.unlink(temp_path)
                raise
            return True
        except Exception as e:
            print(f"Erro ao salvar estado: {e}")
            return False
    
    def add_sent_guid(self, guid: str) -> None:
        """Adiciona GUID à lista de alertas já enviados."""
        if guid not in self.state.sent_guids:
            self.state.sent_guids.append(guid)
    
    def is_guid_sent(self, guid: str) -> bool:
        """Verifica se um GUID já foi enviado."""
        return guid in self.state.sent_guids
    
    def add_ignored_guid(self, guid: str) -> None:
        """Adiciona GUID à lista de alertas ignorados pelo filtro regional."""
        if guid not in self.state.ignored_guids:
            self.state.ignored_guids.append(guid)
    
    def is_guid_ignored(self, guid: str) -> bool:
        """Verifica se um GUID já foi ignorado pelo filtro regional."""
        return guid in self.state.ignored_guids
    
    def is_guid_processed(self, guid: str) -> bool:
        """Verifica se um GUID já foi enviado ou ignorado."""
        return self.is_guid_sent(guid) or self.is_guid_ignored(guid)
    
    def add_alert(self, alert: Dict, max_history: int = 10) -> None:
        """
        Adiciona alerta ao histórico, mantendo apenas os mais recentes.
        
        Args:
            alert: Dicionário com dados do alerta
            max_history: Número máximo de alertas a armazenar
        """
        alert_obj = Alert.from_dict(alert)
        self.max_history = max_history
        self.state.alerts.insert(0, alert_obj)
        self._normalize_alerts()
    
    def get_alerts(self, limit: Optional[int] = None) -> List[Dict]:
        """
        Retorna alertas armazenados como dicionários.
        
        Args:
            limit: Número máximo de alertas a retornar. Se None, retorna todos.
            
        Returns:
            Lista de alertas como dicionários
        """
        self._normalize_alerts()
        alerts = [a.to_dict() for a in self.state.alerts]
        if limit:
            return alerts[:limit]
        return alerts
    
    def get_latest_alerts(self, count: int = 3) -> List[Dict]:
        """Retorna os N alertas mais recentes como dicionários."""
        return self.get_alerts(limit=count)
    
    def set_update_interval(self, period: Optional[str], frequency: int, minutes: int) -> None:
        """Define intervalo de atualização do feed."""
        self.state.update_period = period
        self.state.update_frequency = frequency
    
    def clear_sent_guids(self) -> None:
        """Limpa lista de GUIDs enviados (útil para reprocessar alertas)."""
        self.state.sent_guids = []
