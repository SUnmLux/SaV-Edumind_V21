from typing import Annotated
from pydantic import BaseModel, EmailStr, StringConstraints, Field, model_validator

Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Content = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]

class Credentials(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=128)

class SubjectIn(BaseModel):
    name: Short

class CardIn(BaseModel):
    front: Content
    back: Content

class ReviewIn(BaseModel):
    remembered: bool

class QuestionIn(BaseModel):
    prompt: Content
    options: list[Content] = Field(min_length=3, max_length=3)
    correct: int = Field(ge=0, le=2)

    @model_validator(mode='after')
    def distinct_options(self):
        if len(set(self.options)) != 3:
            raise ValueError('Options must be distinct')
        return self

class Answer(BaseModel):
    question_id: int
    selected: int = Field(ge=0, le=2)

class Submission(BaseModel):
    answers: list[Answer] = Field(min_length=1, max_length=200)
