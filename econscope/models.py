import base64
import json
import logging
import pickle
from datetime import datetime

from flask_login import UserMixin
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import check_password_hash, generate_password_hash

logger = logging.getLogger('econscope')

db = SQLAlchemy()

class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), unique=True, nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    last_login = db.Column(db.DateTime)

    activity_logs = db.relationship('ActivityLog', backref='user', lazy='dynamic')

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    def __repr__(self):
        return f'<User {self.username}>'

class ActivityLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    activity_type = db.Column(db.String(64), nullable=False)
    details = db.Column(db.Text)
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)
    ip_address = db.Column(db.String(45), nullable=True)
    is_anonymous = db.Column(db.Boolean, default=False)

    def __repr__(self):
        if self.is_anonymous:
            return f'<ActivityLog {self.activity_type} by Anonymous ({self.ip_address})>'
        else:
            return f'<ActivityLog {self.activity_type} by User {self.user_id}>'

    @property
    def user_identifier(self):
        if self.is_anonymous:
            return f'Anonymous ({self.ip_address})'
        elif self.user_id:
            return User.query.get(self.user_id).username
        else:
            return 'Unknown'

class PolicySimulationModel(db.Model):
    """Stores trained regression models for policy simulation feature"""
    id = db.Column(db.Integer, primary_key=True)
    country_code = db.Column(db.String(3), nullable=False)
    target_variable = db.Column(db.String(64), nullable=False)
    features = db.Column(db.Text, nullable=False)
    model_data = db.Column(db.Text, nullable=False)
    r_squared = db.Column(db.Float)
    sample_size = db.Column(db.Integer)
    model_type = db.Column(db.String(64), nullable=True, default='linear')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def __repr__(self):
        return f'<PolicySimulationModel {self.country_code} for {self.target_variable}>'

    def store_model(self, model_data):
        """Serialize model object to store in database

        Args:
            model_data: Dictionary containing 'model', 'scaler', 'features', and 'model_type'
        """
        pickled = pickle.dumps(model_data)
        self.model_data = base64.b64encode(pickled).decode('utf-8')

        if 'model_type' in model_data:
            self.model_type = model_data['model_type']

    def load_model(self):
        """Deserialize model object from database

        Returns:
            Dictionary with model data including 'model', 'scaler', 'features', and 'model_type'
        """
        try:
            model_data = pickle.loads(base64.b64decode(self.model_data))

            # For backward compatibility with models that don't have model_type in their data
            if 'model_type' not in model_data and self.model_type:
                model_data['model_type'] = self.model_type

            return model_data
        except Exception as e:
            logger.error(f"Error loading model: {e}")
            return None

    def get_features_list(self):
        """Parse JSON features list"""
        return json.loads(self.features)

class StockPortfolio(db.Model):
    """Stores user's stock portfolios"""
    __tablename__ = 'stock_portfolio'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False)
    name = db.Column(db.String(64), nullable=False)
    description = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    user = db.relationship('User', backref=db.backref('portfolios', lazy='dynamic', cascade='all, delete-orphan'))

    holdings = db.relationship('StockHolding', backref='portfolio', lazy='dynamic', cascade='all, delete-orphan')

    def __repr__(self):
        return f'<StockPortfolio {self.name} by User {self.user_id}>'

    @property
    def total_value(self):
        """Calculate total portfolio value"""
        return sum(holding.current_value for holding in self.holdings)

    @property
    def total_invested(self):
        """Calculate total amount invested"""
        return sum(holding.total_invested for holding in self.holdings)

    @property
    def total_gain_loss(self):
        """Calculate total gain/loss"""
        return self.total_value - self.total_invested

class StockHolding(db.Model):
    """Stores individual stock holdings within a portfolio"""
    __tablename__ = 'stock_holding'

    id = db.Column(db.Integer, primary_key=True)
    portfolio_id = db.Column(db.Integer, db.ForeignKey('stock_portfolio.id', ondelete='CASCADE'), nullable=False)
    symbol = db.Column(db.String(10), nullable=False)
    shares = db.Column(db.Float, nullable=False)
    average_price = db.Column(db.Float, nullable=False)
    current_price = db.Column(db.Float)
    initial_value = db.Column(db.Float)
    is_crypto = db.Column(db.Boolean, default=False)
    last_updated = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def __repr__(self):
        return f'<StockHolding {self.symbol} in Portfolio {self.portfolio_id}>'

    @property
    def total_invested(self):
        """Total value of the holding at the time of purchase."""
        return self.shares * self.average_price

    @property
    def current_value(self):
        """Current market value of the holding."""
        if self.current_price is None:
            return 0.0
        return self.shares * self.current_price

    @property
    def gain_loss(self):
        """The absolute gain or loss in value."""
        if self.current_price is None:
            return 0.0
        return self.current_value - self.total_invested

    @property
    def gain_loss_percentage(self):
        """The percentage gain or loss."""
        if self.total_invested == 0:
            return 0.0
        return (self.gain_loss / self.total_invested) * 100

class PaperPortfolio(db.Model):
    __tablename__ = 'paper_portfolio'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False)
    name = db.Column(db.String(64), nullable=False, default='Paper Trading Portfolio')
    cash = db.Column(db.Float, nullable=False, default=100000.0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    user = db.relationship('User', backref=db.backref('paper_portfolio', uselist=False, cascade='all, delete-orphan'))
    holdings = db.relationship('PaperHolding', backref='portfolio', lazy='dynamic', cascade='all, delete-orphan')

    @property
    def total_value(self):
        holdings_value = sum(h.current_value for h in self.holdings)
        return self.cash + holdings_value

    @property
    def total_gain_loss(self):
        return self.total_value - 100000.0

    @property
    def total_gain_loss_percentage(self):
        if 100000.0 == 0:
            return 0.0
        return (self.total_gain_loss / 100000.0) * 100

class PaperHolding(db.Model):
    __tablename__ = 'paper_holding'
    id = db.Column(db.Integer, primary_key=True)
    portfolio_id = db.Column(db.Integer, db.ForeignKey('paper_portfolio.id', ondelete='CASCADE'), nullable=False)
    symbol = db.Column(db.String(20), nullable=False)
    shares = db.Column(db.Float, nullable=False)
    purchase_price = db.Column(db.Float, nullable=False)
    is_crypto = db.Column(db.Boolean, default=False)
    last_updated = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    current_price = db.Column(db.Float)

    @property
    def purchase_value(self):
        return self.shares * self.purchase_price

    @property
    def current_value(self):
        if self.current_price is None:
            return 0.0
        return self.shares * self.current_price

    @property
    def gain_loss(self):
        if self.current_price is None:
            return 0.0
        return self.current_value - self.purchase_value

    @property
    def gain_loss_percentage(self):
        if self.purchase_value == 0:
            return 0.0
        return (self.gain_loss / self.purchase_value) * 100
